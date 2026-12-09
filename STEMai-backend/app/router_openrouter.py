"""Single OpenRouter caller for the whole backend.

Every failure carries the upstream status so callers can say *why* the model
did not answer instead of "AI service is busy".
"""
import os
import re
import time
import random
import asyncio
import logging
from contextvars import ContextVar

import httpx

from app import model_pool
from app.core.config import (
    LLM_BUDGET_SECONDS,
    LLM_MAX_TOKENS,
    LLM_TIMEOUT_SECONDS,
    SITE_URL,
    APP_TITLE,
)

log = logging.getLogger(__name__)

OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"


def _wants_vision(messages: list) -> bool:
    """True if any message carries an image part — picks the vision pool itself
    so no call site has to name a vision model."""
    for m in messages:
        c = m.get("content")
        if isinstance(c, list) and any(
            isinstance(p, dict) and p.get("type") == "image_url" for p in c
        ):
            return True
    return False


class OpenRouterError(RuntimeError):
    """An OpenRouter call failed. `status` is the upstream HTTP status (0 = network)."""

    def __init__(self, status: int, message: str, model: str | None = None,
                 user_msg: str | None = None):
        self.status = status
        self.model = model
        self._user_msg = user_msg
        super().__init__(message)

    @property
    def client_status(self) -> int:
        """HTTP status this backend should return to the browser."""
        return {
            # NOT 401: the frontend treats any 401 as an expired login and
            # logs the user out. A bad OpenRouter key is a server fault.
            401: 502,   # key rejected
            402: 402,   # out of credits
            429: 429,   # rate limited
            408: 504,   # our own timeout
            0:   502,   # network / DNS
        }.get(self.status, 502)

    @property
    def user_message(self) -> str:
        """Wording safe to show a student, but specific enough to act on."""
        if self._user_msg:
            return self._user_msg
        return {
            401: "The OpenRouter API key was rejected. Check OPENROUTER_API_KEY on the server.",
            402: ("The OpenRouter key has run out of budget for a reply this long. "
                  "Raise the key's limit or add credits, or lower LLM_MAX_TOKENS."),
            404: "The configured AI model does not exist on OpenRouter. Check CHAT_MODEL.",
            429: "The AI is rate limited right now. Please try again in a few seconds.",
            408: "The AI took too long to respond. Please try again.",
            422: "The AI's answers came back in a shape the app could not use. Please try again.",
        }.get(self.status, "The AI service could not be reached. Please try again in a few seconds.")


# ── Server-side key pool ─────────────────────────────────────────────────────
# Students never supply a key. The server holds several and spreads load across
# them at random, because free-tier quota is per key: one key serving everyone
# hits its daily cap by mid-morning. A key that reports 429/402 is rested so the
# next request does not walk straight back into the same wall.
_KEY_COOLDOWN = {429: 300.0, 402: 1800.0, 401: 86400.0}
_key_rested: dict[str, float] = {}


def _keys() -> list[str]:
    """Read at call time: .env may load after this module is imported."""
    raw = os.getenv("OPENROUTER_API_KEYS", "") or os.getenv("OPENROUTER_API_KEY", "")
    return list(dict.fromkeys(k.strip() for k in raw.split(",") if k.strip()))


def _rest_key(key: str, status: int, body: str = "") -> None:
    """Rest a key only for failures that are the *key's* fault.

    Most 429s on the free tier come from the upstream provider being busy with
    that one model — resting a perfectly good key for those would shrink the
    pool for a problem the model cooldown already handles. OpenRouter names the
    provider in those, so that is the tell.
    """
    if status == 429 and "provider_name" in body:
        return
    if key == (own.get() or {}).get("key"):   # the person's own key is never kept or logged here
        return
    wait = _KEY_COOLDOWN.get(status)
    if wait:
        _key_rested[key] = time.time() + wait
        log.warning("openrouter key ...%s rested %.0fs after %s", key[-6:], wait, status)


# ── The person's own key ─────────────────────────────────────────────────────
# Settings lets anyone add their own OpenRouter key. It stays in their browser (a cookie on /api only,
# never stored here) and comes with every AI request; app.py's middleware puts it in `own` for that
# request. It is tried first; when OpenRouter rejects it or it is out of credit, the server's keys take
# over. With no key of their own and the server's keys used up, `own` records that the person should
# be asked for one, and the middleware tells the page (the X-Needs-Key header).
OWN_KEY = re.compile(r"sk-or-[A-Za-z0-9_-]{20,200}")
NEEDS_KEY_MSG = ("STEMai's free AI requests are used up for now. Add your own OpenRouter key in Settings "
                 "to keep going, or try again later.")
own: ContextVar[dict | None] = ContextVar("openrouter_own_key", default=None)


def own_key() -> str | None:
    """This request's own key, while it still works."""
    o = own.get()
    return o["key"] if o and o.get("key") and not o.get("failed") else None


def own_key_failed(status) -> None:
    """The person's key cannot pay for this (rejected, no credit, its own rate limit): use the server's."""
    o = own.get()
    if o is not None:
        o["failed"] = True
    log.warning("own openrouter key failed (%s); using the server's keys", status)


def key_cannot_pay(status: int, body: str = "") -> bool:
    """A failure that is the key's fault rather than the model's (see _rest_key)."""
    return status in (401, 402) or (status == 429 and "provider_name" not in body)


def servers_used_up() -> bool:
    """No own key and every server key is resting: ask the person for one. Records it for the middleware."""
    if own_key() or key_pool_status()["available"]:
        return False
    o = own.get()
    if o is not None:
        o["needs_key"] = True
    return True


def key_pool_status() -> dict:
    """For /api/health: how many keys are configured and how many are usable now."""
    keys = _keys()
    now = time.time()
    return {"configured": len(keys),
            "available": sum(1 for k in keys if _key_rested.get(k, 0) <= now)}


class OpenRouterClient:
    def _key(self) -> str:
        if own_key():
            return own_key()
        keys = _keys()
        if not keys:
            raise OpenRouterError(
                401,
                "No OpenRouter key is set on the server.",
                user_msg="The AI is not configured yet: OPENROUTER_API_KEYS is missing on the server.",
            )
        now = time.time()
        # All rested means every key is capped — still try one rather than
        # refusing outright; the cap may have lifted early.
        live = [k for k in keys if _key_rested.get(k, 0) <= now] or keys
        return random.choice(live)

    async def chat(
        self,
        model: str,
        messages: list,
        temperature: float = 0.4,
        max_tokens: int | None = None,
        response_format: dict | None = None,
    ) -> str:
        """One call to one model. Raises OpenRouterError on any failure."""
        key = self._key()
        headers = {
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json",
            "HTTP-Referer": SITE_URL,
            "X-Title": APP_TITLE,
        }
        payload = {
            "model": model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens or LLM_MAX_TOKENS,
            # Students get a straight answer, not a monologue. Reasoning models
            # otherwise spend the whole max_tokens budget thinking out loud.
            # OpenRouter drops this for models that do not support it.
            "reasoning": {"enabled": False},
        }
        if response_format:
            payload["response_format"] = response_format

        timeout = httpx.Timeout(LLM_TIMEOUT_SECONDS, connect=15.0)
        started = time.monotonic()
        try:
            async with httpx.AsyncClient(timeout=timeout) as client:
                # httpx's timeout is per read, and OpenRouter sends keep-alive bytes while a model is
                # slow, so on its own it never fires: one model took 127 s for one reply. Cap the whole call.
                r = await asyncio.wait_for(client.post(OPENROUTER_URL, headers=headers, json=payload),
                                           LLM_TIMEOUT_SECONDS)
        except (httpx.TimeoutException, asyncio.TimeoutError) as e:
            model_pool.record_fail(model, 408)   # benched: a slow model is the worst wait for a student
            raise OpenRouterError(408, f"timed out after {LLM_TIMEOUT_SECONDS}s", model) from e
        except httpx.HTTPError as e:
            raise OpenRouterError(0, f"network error: {e}", model) from e

        if r.status_code != 200:
            if key == own_key() and key_cannot_pay(r.status_code, r.text):
                own_key_failed(r.status_code)
                return await self.chat(model, messages, temperature, max_tokens, response_format)
            model_pool.record_fail(model, r.status_code, r.headers.get("Retry-After"))
            _rest_key(key, r.status_code, r.text)
            raise OpenRouterError(r.status_code, r.text[:300], model,
                                  user_msg=NEEDS_KEY_MSG if key_cannot_pay(r.status_code, r.text) and servers_used_up() else None)

        data = r.json()
        # OpenRouter can return 200 with an error body (upstream provider failed).
        if isinstance(data.get("error"), dict):
            err = data["error"]
            raise OpenRouterError(int(err.get("code") or 502), str(err.get("message"))[:300], model)

        choices = data.get("choices") or []
        if not choices:
            raise OpenRouterError(502, f"no choices returned by {model}", model)

        content = (choices[0].get("message") or {}).get("content")
        if isinstance(content, list):  # some models return content parts
            content = "".join(
                p.get("text", "") for p in content
                if isinstance(p, dict) and p.get("type") == "text"
            )
        content = (content or "").strip()
        if not content:
            # 204 = it answered with nothing. Not a blip worth retrying: one model did this slowly,
            # twice, and burned 80 s of a student's wait. Bench it and move on.
            model_pool.record_fail(model, 204)
            raise OpenRouterError(204, f"empty content from {model}", model)
        model_pool.record_ok(model, time.monotonic() - started)
        return content

    async def chat_with_fallback(
        self,
        models: list[str],
        messages: list,
        temperature: float = 0.4,
        max_tokens: int | None = None,
        response_format: dict | None = None,
        accept=None,
    ) -> tuple[str, str]:
        """Try each model in order within a total time budget.

        `accept(content) -> bool` (optional) rejects a reply the caller cannot use, such as broken
        JSON from a small free model: that model counts as failed and the next one is tried.

        Returns (content, model_used). Raises the last OpenRouterError if all fail.
        """
        # Pinned slugs (if any) first, then whatever OpenRouter says is free and
        # working right now, ordered by the latency we have actually measured.
        # The pinned ones are a preference, never the only option: that is how a
        # retired ":free" slug used to take the whole app down with it.
        pool = await model_pool.candidates(vision=_wants_vision(messages))
        candidates = list(dict.fromkeys([m for m in models if m] + pool))
        if not candidates:
            raise OpenRouterError(502, "no models available from OpenRouter")

        deadline = time.monotonic() + LLM_BUDGET_SECONDS
        last: OpenRouterError | None = None
        live = [m for m in candidates if not model_pool.cooling_down(m)] or candidates

        for model in live:
            for attempt in (1, 2):
                if time.monotonic() > deadline:
                    raise last or OpenRouterError(408, "LLM budget exhausted", model)
                try:
                    content = await self.chat(
                        model=model,
                        messages=messages,
                        temperature=temperature,
                        max_tokens=max_tokens,
                        response_format=response_format,
                    )
                    if accept and not accept(content):
                        # 422 = answered, but not in a usable shape. Permanent for this model: move on.
                        raise OpenRouterError(422, f"unusable reply from {model}", model)
                    log.info("llm ok model=%s attempt=%d", model, attempt)
                    return content, model
                except OpenRouterError as e:
                    # A 402 on a real model says more about why nothing answered
                    # than a 404 from a retired fallback slug tried afterwards.
                    if last is None or last.status == 404:
                        last = e
                    elif e.status != 404:
                        last = e
                    log.warning("llm fail model=%s attempt=%d status=%s: %s",
                                model, attempt, e.status, e)
                    # A rejected key fails identically on every model. With a
                    # pool, retry on a different key; give up only when the
                    # whole pool is rejected.
                    if e.status == 401:
                        if key_pool_status()["available"] == 0:
                            raise
                        continue
                    # Transient: one quick retry on the same model. Everything
                    # else (402/404/400) is permanent for this model — move on.
                    # (Not 408: a model that just used the whole per-call limit would use it again.)
                    if attempt == 1 and (e.status == 429 or e.status >= 500 or e.status == 0):
                        await asyncio.sleep(1.5)
                        continue
                    break

        raise last or OpenRouterError(502, "all models failed")
