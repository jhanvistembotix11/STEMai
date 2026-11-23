import os


def _csv(name: str, default: str) -> list[str]:
    return [m.strip() for m in os.getenv(name, default).split(",") if m.strip()]


# ── Models ────────────────────────────────────────────────────────────────────
# Nothing is pinned by default. app.model_pool reads OpenRouter's live
# catalogue and routes to the free models that are actually up, ordered by
# measured latency — a slug that gets retired can no longer take the app down.
#
# These stay as an optional *preference*: set one and it is tried first, with
# the live pool still behind it as the safety net. Leave them empty normally.
CHAT_MODEL   = os.getenv("CHAT_MODEL",   "").strip()
VISION_MODEL = os.getenv("VISION_MODEL", "").strip()

FALLBACK_MODELS        = _csv("CHAT_FALLBACK_MODELS",   "")
VISION_FALLBACK_MODELS = _csv("VISION_FALLBACK_MODELS", "")

# Ceiling on reply length. OpenRouter charges against the key's remaining
# budget up front, so a key with a low spend limit returns 402 ("you requested
# up to N tokens, but can only afford M") until this fits under M.
LLM_MAX_TOKENS = int(os.getenv("LLM_MAX_TOKENS", "900"))

# ── Timeouts ──────────────────────────────────────────────────────────────────
# Total budget must stay under nginx/gunicorn's 120s or the user gets a 504
# before the app can answer.
# Per-model timeout stays well under the total budget on purpose: at 60s one
# stalled model used to burn the whole 45s budget and the user saw a timeout
# instead of the next model's answer.
LLM_TIMEOUT_SECONDS = float(os.getenv("LLM_TIMEOUT_SECONDS", "25"))
LLM_BUDGET_SECONDS  = float(os.getenv("LLM_BUDGET_SECONDS",  "90"))

# ── Site identity (OpenRouter attribution headers) ────────────────────────────
SITE_URL  = os.getenv("SITE_URL",  "https://learn.blockzieai.com").strip()
APP_TITLE = os.getenv("APP_TITLE", "STEMbotix AI Teacher").strip()
