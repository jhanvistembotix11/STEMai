"""Live free-model pool for OpenRouter.

Hardcoded slugs rot. A model that was ":free" last month 404s today, and the
paid model pinned behind it 402s on a key with no credits — which is exactly
how chat and Blockzie both died. So we never pin. Two live sources decide:

  1. OpenRouter's own catalogue — which free models exist *right now*, and
     which of them are text-out chat models rather than music/guardrail/embed
     endpoints that would answer a student with nothing.
  2. free-model-pulse (github.com/mohabdelkarim/free-model-pulse) — a public
     benchmark that clocks every free model every few hours. We use its median
     latency and success rate as the cold-start ranking, so the very first
     request already goes to a fast model instead of discovering one the slow
     way. Our own measurements override it as soon as we have any.

Public surface (used by app.router_openrouter, which every route goes through):
    await candidates(vision=False)  -> ordered slugs to try
    record_ok(model, seconds)       -> our own latency, overrides the prior
    record_fail(model, status, ra)  -> benches a model for a while
    cooling_down(model)             -> is it benched right now
    snapshot()                      -> what /api/health reports
"""
import os
import csv
import time
import asyncio
import logging

import httpx

log = logging.getLogger(__name__)

CATALOGUE_URL = "https://openrouter.ai/api/v1/models"
PULSE_URL = ("https://raw.githubusercontent.com/mohabdelkarim/free-model-pulse"
             "/main/data/derived/model_index.csv")

POOL_TTL    = float(os.getenv("MODEL_POOL_TTL_SECONDS", "900"))
POOL_SIZE   = int(os.getenv("MODEL_POOL_SIZE", "6"))
MIN_CONTEXT = int(os.getenv("MODEL_POOL_MIN_CONTEXT", "16000"))
# A model that fails this often in the public benchmark is not worth a student's
# wait, however fast it is when it does answer.
MIN_SUCCESS = float(os.getenv("MODEL_POOL_MIN_SUCCESS", "0.85"))
# Paid models are opt-in. Off by default: a key with no credits only gets 402s.
ALLOW_PAID  = os.getenv("ALLOW_PAID_MODELS", "false").lower() == "true"

# What an unranked, unmeasured model is assumed to cost. The explore/exploit
# knob: anything we have clocked faster than this is preferred outright.
_SEED_LATENCY = float(os.getenv("MODEL_POOL_SEED_LATENCY", "20"))
_EWMA_ALPHA = 0.3

# Rate limits clear in seconds; an exhausted budget or a dead slug does not.
# 403 is the catalogue lying: some ":free" models are gated to "agentic
# harnesses" and reject us however we ask, so bench them like a dead slug.
# A timeout is the worst case for a student watching a spinner — it burns the
# whole request budget — so it is benched hard too.
# 204 is our own code for a model that answered with empty content.
_COOLDOWN = {429: 60.0, 402: 900.0, 403: 3600.0, 404: 3600.0, 400: 600.0,
             408: 300.0, 0: 120.0, 204: 600.0}

# Free, but not chat: music, speech, guardrail and embedding endpoints. Modality
# metadata catches most; these catch the ones that ship it wrong. Keyword list
# taken from free-model-pulse, which hit the same problem.
_DENY = ("lyria", "imagen", "dall-e", "stable-diffusion", "sdxl", "whisper",
         "tts", "speech", "audio", "music", "video", "embed", "rerank",
         "guard", "safety", "moderat")

# openrouter/free is OpenRouter's own router over the free tier — the one slug
# that cannot go stale, so it is the last resort and never a ranked candidate.
_SEED = ["openrouter/free"]

_catalogue: dict[bool, list[str]] = {}
_prior: dict[str, float] = {}      # slug -> benchmarked median latency
_fetched_at = 0.0
_lock = asyncio.Lock()
_stats: dict[str, dict] = {}       # slug -> {latency, measured, until, fails}


def _stat(model: str) -> dict:
    return _stats.setdefault(
        model, {"latency": _SEED_LATENCY, "measured": False, "until": 0.0, "fails": 0})


def _cost(model: str) -> float:
    """Ranking score: our own measurement if we have one, else the benchmark."""
    s = _stat(model)
    return s["latency"] if s["measured"] else _prior.get(model, _SEED_LATENCY)


def record_ok(model: str, seconds: float) -> None:
    s = _stat(model)
    base = s["latency"] if s["measured"] else _prior.get(model, seconds)
    s["latency"] = _EWMA_ALPHA * seconds + (1 - _EWMA_ALPHA) * base
    s["measured"] = True
    s["until"] = 0.0
    s["fails"] = 0


def record_fail(model: str, status: int, retry_after: str | None = None) -> None:
    wait = _COOLDOWN.get(status)
    if wait is None:
        return
    if status == 429 and retry_after:
        # Providers send Retry-After on 429; trust it when it is a sane number.
        try:
            wait = min(max(float(retry_after), 1.0), 300.0)
        except ValueError:
            pass
    s = _stat(model)
    s["fails"] += 1
    s["until"] = time.time() + wait


def cooling_down(model: str) -> bool:
    return _stat(model)["until"] > time.time()


def _is_free(m: dict) -> bool:
    p = m.get("pricing") or {}
    try:
        return float(p.get("prompt", 1)) == 0 and float(p.get("completion", 1)) == 0
    except (TypeError, ValueError):
        return False


def _usable(m: dict, vision: bool) -> bool:
    mid = (m.get("id") or "").lower()
    if not mid or m.get("disabled") or m.get("hidden"):
        return False
    if mid in [s.lower() for s in _SEED]:
        return False          # the router itself: last resort, never ranked
    arch = m.get("architecture") or {}
    ins = arch.get("input_modalities") or ["text"]
    if (arch.get("output_modalities") or ["text"]) != ["text"]:
        return False          # music/audio/image generators answer nothing useful
    if "text" not in ins or (vision and "image" not in ins):
        return False
    if "max_tokens" not in (m.get("supported_parameters") or []):
        return False
    if (m.get("context_length") or 0) < MIN_CONTEXT:
        return False
    name = (m.get("name") or "").lower()
    if any(k in mid or k in name for k in _DENY):
        return False
    return ALLOW_PAID or _is_free(m)


async def _fetch_prior(client: httpx.AsyncClient) -> None:
    """Seed latencies from the public benchmark. Optional: ranking still works
    without it, just colder."""
    try:
        r = await client.get(PULSE_URL)
        r.raise_for_status()
        rows = csv.DictReader(r.text.splitlines())
        _prior.clear()
        for row in rows:
            try:
                if float(row["success_rate"]) < MIN_SUCCESS:
                    continue
                _prior[row["model_id"]] = float(row["latency_sec_median"])
            except (KeyError, ValueError, TypeError):
                continue
        log.info("model pool: %d benchmarked latencies loaded", len(_prior))
    except (httpx.HTTPError, ValueError) as e:
        log.warning("model pool: benchmark prior unavailable (%s), ranking cold", e)


async def _refresh() -> None:
    """Pull both sources. Keeps the previous list if OpenRouter is unreachable."""
    global _fetched_at
    async with _lock:
        if time.time() - _fetched_at < POOL_TTL and _catalogue:
            return
        try:
            async with httpx.AsyncClient(timeout=20.0) as client:
                r = await client.get(CATALOGUE_URL)
                r.raise_for_status()
                data = r.json().get("data") or []
                await _fetch_prior(client)
        except (httpx.HTTPError, ValueError) as e:
            log.warning("model pool refresh failed, keeping previous list: %s", e)
            _fetched_at = time.time() - POOL_TTL + 60.0   # retry in a minute
            return

        for vision in (False, True):
            picked = [m for m in data if _usable(m, vision)]
            # Tie-break before anything is measured or benchmarked: prefer models
            # that do not think out loud by default (they answer a student in
            # seconds, not a minute), then bigger context.
            picked.sort(key=lambda m: (
                bool((m.get("reasoning") or {}).get("default_enabled")),
                -(m.get("context_length") or 0),
            ))
            _catalogue[vision] = [m["id"] for m in picked]
        _fetched_at = time.time()
        log.info("model pool refreshed: %d chat / %d vision free models",
                 len(_catalogue[False]), len(_catalogue[True]))


async def candidates(vision: bool = False, limit: int | None = None) -> list[str]:
    """Models to try, fastest first, benched ones last."""
    await _refresh()
    pool = list(_catalogue.get(vision) or [])
    order = {m: i for i, m in enumerate(pool)}
    pool.sort(key=lambda m: (cooling_down(m), _cost(m), order[m]))
    return (pool + [s for s in _SEED if s not in pool])[: (limit or POOL_SIZE)]


def snapshot() -> dict:
    """Pool state for /api/health — the first thing to look at when AI 'is busy'."""
    return {
        "age_seconds": round(time.time() - _fetched_at, 1) if _fetched_at else None,
        "benchmarked": len(_prior),
        "chat": _catalogue.get(False, []),
        "vision": _catalogue.get(True, []),
        "measured": {
            m: {"latency_s": round(_cost(m), 2),
                "source": "measured" if s["measured"] else "benchmark",
                "cooling_for_s": max(0, round(s["until"] - time.time())),
                "fails": s["fails"]}
            for m, s in _stats.items()
        },
    }
