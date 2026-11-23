"""The block builder's model calls: streamed OpenRouter requests with a thinking limit.

A reasoning model can plan for ten minutes and never write a line. Each request streams, so the
answer's start is seen; past the limit for its effort the request is stopped and the model is
asked to write the reply straight away, with thinking off, from the notes it made so far.

Models come from STEMai's live pool (app/model_pool.py: OpenRouter's free catalogue, ranked by the
free-model-pulse benchmark and our own measurements), like every other AI call here; nothing is
pinned. Failures are reported to the pool, so chat and builds bench the same broken models.

Ported from GenZie (worker/llm/openrouter.js, limit.js, models.js). Keys: the person's own key
first when they added one in Settings, then the server's OPENROUTER_API_KEYS pool.
"""
from __future__ import annotations

import json
import logging
import os
import re
import time

import httpx

from app import model_pool
from app.router_openrouter import NEEDS_KEY_MSG, _rest_key, own, own_key, own_key_failed, servers_used_up

log = logging.getLogger("stembotix.blocks")

API = "https://openrouter.ai/api/v1"

# Models that wrote programs unrelated to the request in GenZie's testing: filtered out of the pool.
EXCLUDED = re.compile(r"gemma-4-31b|laguna-s-2\.1", re.I)
# A busy model hands the request to the next. Free models often fail in a second (overloaded,
# rate-limited), so a request tries up to this many before giving up; the 10-minute budget still caps it.
MAX_TRIES = 6

EFFORT = "medium"                                          # every build thinks at this effort
THINK_LIMIT_S = {"none": 60, "low": 60, "medium": 150, "high": 300}
IDLE_S = 120                                               # a silent provider is given up on after this


class LLMError(Exception):
    def __init__(self, code, message: str, notes: str = ""):
        super().__init__(message)
        self.code = code
        self.notes = notes


def _api_error(err, status) -> LLMError:
    err = err or {}
    meta = err.get("metadata") or {}
    detail = meta.get("raw") or meta.get("provider_name") or ""
    msg = (err.get("message") or f"HTTP {status}") + (f" ({str(detail)[:120]})" if detail else "")
    if re.search(r"per.?day", f"{msg} {detail}", re.I):
        return LLMError("daily", "Today's free AI requests on the server's keys are used up. Try again tomorrow.")
    return LLMError(err.get("code") or status, msg)


def failure_kind(e: LLMError) -> str:
    """'key': this key cannot pay for it (try another key); 'fatal': nothing else can fix it;
    'busy': the provider is struggling (try another model now); 'model': skip this model for a week."""
    code = e.code
    if code in ("daily", 401, 402):
        return "key"
    if code in ("stopped", "budget", "thinkcap"):
        return "fatal"
    if code == 429 or (isinstance(code, int) and 500 <= code <= 599) or re.search(
            r"provider returned|overload|temporarily|unavailable|no instances|capacity|rate.?limit|too many|"
            r"timed? ?out|busy|went quiet|returned nothing|ran out of room", str(e), re.I):
        return "busy"
    return "model"


async def _ask(client: httpx.AsyncClient, messages, key, model, effort, emit, limit_s) -> str:
    """One streamed request. Raises LLMError('thinkcap', notes=thinking so far) past `limit_s` of thinking
    (None: no thinking limit, only the idle timeout and the request budget)."""
    body = {"model": model, "stream": True, "messages": messages}
    if effort:   # None: the model's own default (for models whose thinking cannot be turned off)
        body["reasoning"] = {"enabled": False} if effort == "none" else {"effort": effort, "exclude": False}
    headers = {"Authorization": f"Bearer {key}", "HTTP-Referer": os.getenv("SITE_URL", "https://learn.blockzieai.com"),
               "X-Title": "STEMbotix Blockzie"}
    reasoning, content, finish, writing = "", "", None, False
    started = time.monotonic()
    try:
        async with client.stream("POST", API + "/chat/completions", json=body, headers=headers) as resp:
            if resp.status_code != 200:
                try:
                    data = json.loads(await resp.aread())
                except ValueError:
                    data = {}
                raise _api_error(data.get("error"), resp.status_code)
            async for line in resp.aiter_lines():
                line = line.strip()
                if line.startswith("data:") and line[5:].strip() not in ("", "[DONE]"):
                    try:
                        ev = json.loads(line[5:])
                    except ValueError:
                        ev = {}
                    if ev.get("error"):
                        raise _api_error(ev["error"], 502)
                    c = (ev.get("choices") or [{}])[0]
                    d = c.get("delta") or c.get("message") or {}
                    if d.get("reasoning"):
                        reasoning += d["reasoning"]
                    elif isinstance(d.get("reasoning_details"), list):
                        reasoning += "".join((r or {}).get("text") or (r or {}).get("summary") or ""
                                             for r in d["reasoning_details"])
                    if d.get("content"):
                        content += d["content"]
                        if not writing:
                            writing = True
                            await emit({"t": "phase", "phase": "writing"})
                    finish = c.get("finish_reason") or finish
                if limit_s and not writing and time.monotonic() - started > limit_s:
                    raise LLMError("thinkcap", "Thinking time is up.", notes=reasoning)
    except httpx.ReadTimeout as e:
        raise LLMError(504, "That model went quiet for two minutes") from e
    except httpx.HTTPError as e:
        raise LLMError(504, f"Network error: {e}") from e
    content = re.sub(r"```[a-z]*", "", content, flags=re.I).strip()
    if not content:
        raise LLMError(503, "That model ran out of room before answering" if finish == "length"
                       else "That model returned nothing")
    return content


async def _ask_resilient(messages, keys: list[str], effort, emit, limit_s) -> dict:
    """`_ask` with model hand-over and key fallback. Returns {reply, model}.

    Models are the live pool's, fastest first and benched ones last. Failures are reported to
    the pool; successes are not, because a build's minutes of thinking are not a chat latency
    and would push good models down the chat ranking.
    """
    # The person's own key, once it has failed in this request, is not tried again by later calls.
    mine = (own.get() or {}).get("key")
    keys = [k for k in keys if k != mine or own_key()]
    if not keys:
        raise LLMError("needs_key", NEEDS_KEY_MSG)
    order = [m for m in await model_pool.candidates(limit=MAX_TRIES + 4) if not EXCLUDED.search(m)]
    last, key_i = None, 0
    async with httpx.AsyncClient(timeout=httpx.Timeout(IDLE_S, connect=15)) as client:
        for i, model in enumerate(order[:MAX_TRIES]):
            if last is not None:
                await emit({"t": "phase", "phase": "retrying"})
            use = effort
            while True:
                try:
                    reply = await _ask(client, messages, keys[key_i], model, use, emit, limit_s)
                    return {"reply": reply, "model": model}
                except LLMError as e:
                    # Some pool models refuse to have their thinking turned off: the same model with its
                    # default thinking is still a good answer, so ask again rather than benching it.
                    if use == "none" and re.search(r"reasoning is mandatory|cannot be disabled", str(e), re.I):
                        use = None
                        continue
                    kind = failure_kind(e)
                    if e.code != "thinkcap":
                        log.warning("blocks: %s failed (%s): %s %s", model, kind, e.code, e)
                    if kind == "key":
                        if keys[key_i] == mine:          # the person's own key: the server's keys follow it
                            own_key_failed(e.code)
                        else:
                            _rest_key(keys[key_i], 429 if e.code == "daily" else int(e.code))
                        if key_i + 1 < len(keys):
                            key_i += 1
                            continue                     # same model, next key
                        if servers_used_up():
                            raise LLMError("needs_key", NEEDS_KEY_MSG)
                        raise
                    if kind == "fatal":
                        raise
                    # The pool benches by status: 429 briefly, dead or gated slugs (400/403/404) for longer,
                    # a model that went quiet like a timeout (408), any other provider failure a little (0).
                    status = e.code if isinstance(e.code, int) else 0
                    model_pool.record_fail(model, 408 if status == 504 else status if kind == "busy" else (status or 404))
                    last = e
                    break
    raise LLMError("models", f"Tried {min(len(order), MAX_TRIES)} models and none could answer ({last}).")


def wrap_up_message(notes: str) -> str:
    text = ("Your thinking time is up. Decide anything still open in the simplest way that does what the "
            "student asked, and write the reply now in the required shape (MESSAGE, PLAN, SETUP, PROGRAM). Do not plan again.")
    if not notes:
        return text
    return text + " Your notes so far are below; they may be unfinished.\n\n<notes>\n" + notes[-12000:] + "\n</notes>"


async def ask(messages, keys: list[str], effort: str, emit) -> dict:
    """The model's reply to `messages`: {reply, model, wrapped}. Stops over-long thinking and asks
    for the reply from the notes, with thinking off."""
    try:
        out = await _ask_resilient(messages, keys, effort, emit, THINK_LIMIT_S.get(effort, 150))
        return {**out, "wrapped": False}
    except LLMError as e:
        if e.code != "thinkcap":
            raise
        log.info("blocks: thinking limit reached (effort %s); asking for the program from its notes", effort)
        await emit({"t": "phase", "phase": "wrapup"})
        out = await _ask_resilient(messages + [{"role": "user", "content": wrap_up_message(e.notes)}],
                                   keys, "none", emit, None)   # the reply from the notes is never cut off
        return {**out, "wrapped": True}
