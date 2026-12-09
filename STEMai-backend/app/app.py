import sys
import os
import asyncio
import logging
from pathlib import Path
from contextlib import asynccontextmanager

from dotenv import load_dotenv
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.storage import init_db

# ---------------------------------------------------
# Windows event loop fix
# ---------------------------------------------------
if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsProactorEventLoopPolicy())

# ---------------------------------------------------
# Load environment variables
# Repo-root .env is the shared one (the frontend reads it too); a
# backend-local .env overrides it for dev.
# ---------------------------------------------------
# Repo-root .env is shared by both services; a per-service .env overrides it.
# Neither overrides a real environment variable, so systemd Environment= and
# `FRONTEND_PORT=3001 python app.py` still win (staged cutovers rely on that).
load_dotenv(Path(__file__).resolve().parents[2] / ".env")
load_dotenv()

# Imported after load_dotenv so model/env defaults resolve correctly.
from app import model_pool  # noqa: E402
from app.router_openrouter import key_pool_status  # noqa: E402
from app.core.config import CHAT_MODEL, VISION_MODEL, FALLBACK_MODELS, SITE_URL  # noqa: E402

# ---------------------------------------------------
# Env config
# ---------------------------------------------------


APP_NAME = os.getenv("APP_NAME", "STEMbotix backend").strip()
APP_ENV  = os.getenv("APP_ENV",  "development").strip()
DEBUG    = os.getenv("DEBUG",    "false").lower() == "true"

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "DEBUG" if DEBUG else "INFO").upper(),
    format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
)
log = logging.getLogger("stembotix")

# CORS — "*" with credentials is rejected by browsers, so default to the real
# origins instead.
ALLOW_ORIGINS_RAW = os.getenv("ALLOW_ORIGINS", "").strip()
ALLOW_ORIGINS = list(dict.fromkeys(
    [x.strip() for x in ALLOW_ORIGINS_RAW.split(",") if x.strip()]
    or [SITE_URL, "http://localhost:3000", "http://127.0.0.1:3000"]
))

# ---------------------------------------------------
# Lifespan
# ---------------------------------------------------
@asynccontextmanager
async def lifespan(app: FastAPI):
    log.info("STEMbotix backend starting (env=%s, debug=%s)", APP_ENV, DEBUG)
    log.info("model pins chat=%s vision=%s fallbacks=%s (empty = live free pool)",
             CHAT_MODEL or "-", VISION_MODEL or "-", FALLBACK_MODELS or "-")
    log.info("openrouter keys: %s", key_pool_status())
    log.info("cors origins: %s", ALLOW_ORIGINS)

    if APP_ENV == "production":
        # A guessable signing secret means anyone can mint a valid session token
        # for any user. An exact-match check missed real placeholders like
        # "stembotix-ai-secret-key-change-in-production", so reject the whole
        # family: anything short, or anything that still says "change".
        secret = os.getenv("AUTH_SECRET", "").strip()
        weak = (
            not secret
            or len(secret) < 32
            or any(w in secret.lower() for w in ("change", "placeholder", "example", "secret-key", "your-"))
        )
        if weak:
            raise RuntimeError(
                "AUTH_SECRET is missing or looks like a placeholder. "
                "Generate one with: python3 -c 'import secrets; print(secrets.token_urlsafe(48))' "
                "-- note that changing it logs every user out once."
            )
        if not key_pool_status()["configured"]:
            log.warning("no OpenRouter keys set - every AI request will fail")

    init_db()
    log.info("database initialized")

    yield

    log.info("shutting down")


# ---------------------------------------------------
# Create app
# ---------------------------------------------------
app = FastAPI(
    title="STEMbotix AI Backend",
    version="1.0.0",
    lifespan=lifespan
)

# ---------------------------------------------------
# CORS
# ---------------------------------------------------
app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOW_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["X-Needs-Key"],   # in development the page is on another port (see OwnKey)
)


# ---------------------------------------------------
# The person's own OpenRouter key (Settings in the page)
# ---------------------------------------------------
from starlette.requests import cookie_parser  # noqa: E402
from app.router_openrouter import OWN_KEY, own  # noqa: E402


class OwnKey:
    """Puts the `or_key` cookie (the person's own OpenRouter key, kept in their browser) into
    router_openrouter.own for this request, and adds X-Needs-Key: 1 to the response when the
    server's keys ran out and the person has none, so the page can open Settings."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        cookie = next((v.decode("latin-1") for k, v in scope["headers"] if k == b"cookie"), "")
        key = cookie_parser(cookie).get("or_key", "").strip()
        state = {"key": key if OWN_KEY.fullmatch(key) else None}
        token = own.set(state)

        async def send_(msg):
            if msg["type"] == "http.response.start" and state.get("needs_key"):
                msg = {**msg, "headers": [*msg.get("headers", []), (b"x-needs-key", b"1")]}
            await send(msg)

        try:
            await self.app(scope, receive, send_)
        finally:
            own.reset(token)


app.add_middleware(OwnKey)

# ---------------------------------------------------
# Import routers
# ---------------------------------------------------
from app.api.routes import (
    auth,
    blockzie,
    chat,
    voice,
    iot,
    firmware,
    agents,
    programming_lab,
    esp32_simulator,
    blocks
)

# ---------------------------------------------------
# Register routers
# ---------------------------------------------------
app.include_router(blockzie.router)
app.include_router(auth.router)
app.include_router(chat.router, prefix="/api")
app.include_router(voice.router, prefix="/api")
# simulator.router is NOT registered: it also answered POST /api/sim_ai and, being registered first,
# hid esp32_simulator's handler — with resistor pins named a/b where the page uses p1/p2, so every
# resistor wire the AI drew came out invalid. esp32_simulator (below) is the one that matches the page.
app.include_router(iot.router, prefix="/api")
app.include_router(firmware.router, prefix="/api")
app.include_router(agents.router, prefix="/api")
app.include_router(blocks.router)                 # block builder, prefix /api/blocks
app.include_router(programming_lab.router)        # prefix="/api/lab" built into router
app.include_router(esp32_simulator.router)         # prefix-less, routes use /api/sim_ai etc.

# ---------------------------------------------------
# Root / Health / Diagnostics
# ---------------------------------------------------
@app.get("/")
async def root():
    return {"ok": True, "service": APP_NAME, "env": APP_ENV}


@app.get("/health")
@app.get("/api/health")
async def health():
    # Warm the pool so health is diagnostic on a cold process too; the refresh
    # is cached, so this is a no-op on every call but the first.
    await model_pool.candidates()
    return {
        "ok": True,
        "service": APP_NAME,
        "env": APP_ENV,
        "site_url": SITE_URL,
        "models": {
            "pinned_chat": CHAT_MODEL or None,
            "pinned_vision": VISION_MODEL or None,
            "pinned_fallbacks": FALLBACK_MODELS,
            "pool": model_pool.snapshot(),
        },
        "openrouter_keys": key_pool_status(),
        "cors": ALLOW_ORIGINS,
    }


@app.get("/api/llm-selftest")
async def llm_selftest():
    """One real call to the configured chat model.

    This is the endpoint to hit when users report "AI service is busy": it
    returns the actual OpenRouter status instead of a generic message.
    """
    from app.router_openrouter import OpenRouterClient, OpenRouterError
    try:
        reply, model_used = await OpenRouterClient().chat_with_fallback(
            models=[CHAT_MODEL, *FALLBACK_MODELS],
            messages=[{"role": "user", "content": "Reply with the single word: ok"}],
            max_tokens=10,
        )
        return {"ok": True, "model_used": model_used, "reply": reply}
    except OpenRouterError as e:
        return {
            "ok": False,
            "openrouter_status": e.status,
            "model": e.model,
            "detail": str(e)[:300],
            "message": e.user_message,
        }
