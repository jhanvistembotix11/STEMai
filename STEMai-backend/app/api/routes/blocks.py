"""The Blockzie block builder (app/blocks): a chat request in, blocks on the canvas out.

  POST /api/blocks/think   plans and writes the program; streams progress, ends with one of
                           answer (a question was asked), steps (students: the program to build by
                           hand) or setup (teachers: what the editor needs before placing)
  POST /api/blocks/place   teachers only: compiles for the set-up editor, repairs once, ends with
                           result (XML to place) or setup (a repaired program needs one more step)
  POST /api/blocks/explain Check my program: reads the canvas and ends with answer (what it does,
                           what goes wrong, how to fix it). Places nothing.

Both stream one JSON event per line. A beat every 15 s keeps nginx and the Flask proxy from
timing out while a model thinks; a build may take several minutes.
"""
import asyncio
import json
import logging
import secrets
import time
import zlib

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse

from app.blocks import brain
from app.blocks.llm import LLMError
from app.core.auth import get_current_user
from app.router_openrouter import _keys, own_key

log = logging.getLogger("stembotix.blocks")
router = APIRouter(prefix="/api/blocks")

BUDGET_S = 10 * 60      # one request, from the first model call to the last
SESSION_S = 3600        # a build's think -> place hand-over lives this long
_sessions: dict[str, dict] = {}   # ponytail: in-process; needs a shared store if the backend runs >1 worker


def _user_keys(user) -> list[str]:
    """The person's own key first (Settings), then the server's keys, starting from one fixed per user
    so a user's requests share a key."""
    keys, own = _keys(), own_key()
    if not keys and not own:
        raise HTTPException(503, "The AI is not configured yet: OPENROUTER_API_KEYS is missing on the server.")
    i = zlib.crc32(user["id"].encode()) % len(keys) if keys else 0
    return ([own] if own else []) + keys[i:] + keys[:i]


def _message(e: Exception) -> dict:
    """What a failure means to the person, without model names or internals."""
    code = getattr(e, "code", None)
    if code == "daily":
        return {"code": "daily", "message": str(e)}
    if code == "budget":
        return {"code": "budget", "message": "This took too long. Try a shorter or simpler request."}
    if code == "models":
        return {"code": "models", "message": "Every AI model tried is busy right now. Wait a minute and try again."}
    if code in ("session", "needs_key"):
        return {"code": code, "message": str(e)}
    log.exception("blocks: build failed", exc_info=e)
    return {"code": "failed", "message": "The blocks could not be built right now. Try again in a minute."}


def _stream(work):
    """Runs `work(emit)` and streams its events, then its final event, as NDJSON."""
    async def gen():
        q: asyncio.Queue = asyncio.Queue()

        async def emit(ev):
            await q.put(ev)

        async def run():
            try:
                await q.put(await asyncio.wait_for(work(emit), BUDGET_S))
            except asyncio.TimeoutError:
                await q.put({"t": "error", **_message(LLMError("budget", "budget"))})
            except Exception as e:  # noqa: BLE001 - every failure becomes a message on the stream
                await q.put({"t": "error", **_message(e)})
            finally:
                await q.put(None)

        task = asyncio.create_task(run())
        # Browsers hold back the first bytes of a response; this pad releases them at once.
        yield json.dumps({"t": "beat", "pad": " " * 2048}) + "\n"
        try:
            while True:
                try:
                    ev = await asyncio.wait_for(q.get(), 15)
                except asyncio.TimeoutError:
                    yield '{"t":"beat"}\n'
                    continue
                if ev is None:
                    break
                yield json.dumps(ev) + "\n"
        finally:
            task.cancel()        # the person stopped or left: stop the model call too

    return StreamingResponse(gen(), media_type="application/x-ndjson",
                             headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})


def _save(session: dict) -> str:
    now = time.time()
    for k in [k for k, s in _sessions.items() if s["exp"] < now]:
        del _sessions[k]
    sid = secrets.token_urlsafe(16)
    _sessions[sid] = {**session, "exp": now + SESSION_S}
    return sid


@router.post("/think")
async def think(request: Request, user=Depends(get_current_user)):
    body = await request.json()
    prompt = str(body.get("prompt") or "").strip()[:4000]
    if not prompt:
        raise HTTPException(400, "Describe what to build.")
    role = (user.get("role") or "student").lower()
    keys = _user_keys(user)
    st, editor, dev = body.get("state") or {}, body.get("editor") or {}, body.get("deviceExts") or []
    canvas = body.get("canvas") or []

    async def work(emit):
        out = await brain.think(prompt, st, editor, dev, canvas, keys, emit)
        p = out["parsed"]
        log.info("blocks think user=%s role=%s instant=%s model=%s wrapped=%s picks=%s answered=%s kit=%s edited=%s",
                 user["id"], role, out["instant"], out["call"]["model"], out["call"]["wrapped"], out["picks"],
                 bool(out.get("answer")), out["kit"], out["edited"])
        done = {"message": p["message"], "plan": p["plan"]}
        if out.get("answer"):
            return {"t": "answer", **done}
        if role != "teacher":
            # Students build it themselves: the same checked program, in the palette's words.
            await emit({"t": "phase", "phase": "checking"})
            return {"t": "steps", **await brain.steps(out, st, editor, dev, keys, emit)}
        sid = _save({"uid": user["id"], "prompt": prompt, "messages": out["messages"], "reply": out["call"]["reply"],
                     "round": 0, "before": out["catalog_ops"], "effort": out["effort"], "kit": out["kit"]})
        return {"t": "setup", **done, "setup": out["setup"], "extensions": out["extensions"], "session": sid}

    return _stream(work)


@router.post("/explain")
async def explain(request: Request, user=Depends(get_current_user)):
    """Check my program: what the program on the canvas does, what goes wrong, how to fix it.
    Text only, nothing is placed, so students and teachers both may use it."""
    body = await request.json()
    keys = _user_keys(user)
    goal = str(body.get("goal") or "").strip()[:2000]
    editor, canvas = body.get("editor") or {}, body.get("canvas") or []

    async def work(emit):
        out = await brain.explain(goal, editor, canvas, keys, emit)
        if out.get("empty"):
            return {"t": "answer", "plan": [], "message": [
                "There is no program on the canvas to check yet. Add some blocks that start with a hat, "
                "like when green flag clicked, or ask me to build one."]}
        log.info("blocks explain user=%s model=%s goal=%s", user["id"], out["model"], bool(goal))
        return {"t": "answer", "message": out["lines"], "plan": []}

    return _stream(work)


@router.post("/place")
async def place(request: Request, user=Depends(get_current_user)):
    if (user.get("role") or "").lower() != "teacher":
        raise HTTPException(403, "Only teachers can have blocks placed for them.")
    body = await request.json()
    keys = _user_keys(user)
    s = _sessions.get(str(body.get("session") or ""))
    st, editor, dev = body.get("state") or {}, body.get("editor") or {}, body.get("deviceExts") or []

    async def work(emit):
        if not s or s["uid"] != user["id"] or s["exp"] < time.time():
            raise LLMError("session", "This request expired. Send it again.")
        r = await brain.place(s, st, editor, dev, body.get("setupProblems") or [], keys, emit)
        if r.get("again"):
            sid = _save({**s, **r["again"]["session"]})
            return {"t": "setup", "setup": r["again"]["setup"], "extensions": r["again"]["extensions"],
                    "session": sid, "message": [], "plan": []}
        f = r["final"]
        result = f["result"]
        log.info("blocks place user=%s blocks=%s left_out=%s fixed=%s", user["id"], result["count"],
                 len(result["skipped"]), bool(r["fix"]))
        if not result["count"]:
            why = (f"This editor has no block for: {result['missing']}. Try describing it another way."
                   if result["missing"] else "No program could be built from this request. Try describing it differently.")
            return {"t": "error", "code": "no_program", "message": why}
        return {"t": "result", "result": brain.for_page(result), "message": f["parsed"]["message"],
                "plan": f["parsed"]["plan"], "fixFailed": bool(r["fix"] and r["fix"].get("error"))}

    return _stream(work)
