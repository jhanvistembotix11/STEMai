# =============================================================
# STEMbotix Programming Lab — FINAL PRODUCTION BACKEND
# FULLY COMPATIBLE WITH YOUR FRONTEND (NO UI CHANGE)
# =============================================================

from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse
import asyncio, json
from app.core.config import CHAT_MODEL, FALLBACK_MODELS #type:ignore
from app.router_openrouter import OpenRouterClient, OpenRouterError #type:ignore
# Sandboxed student-code runner: one-shot runs and interactive terminal sessions.
from app.services.code_runner import run_code, send_input, start_session, stop_session

_client = OpenRouterClient()

router = APIRouter(prefix="/api/lab", tags=["programming-lab"])


# =============================================================
# AI CALL
# =============================================================
async def call_ai(prompt, code_only: bool = True):
    """Call the AI and (when code_only=True) return ONLY the source code,
    stripping any prose, markdown fences, or explanations the model adds."""
    import re

    system_msg = (
        "You are an expert coding assistant. "
        "Return ONLY the raw source code — no explanations, no prose, "
        "no markdown fences, no extra text. "
        "If you must include a comment, use a code comment (#, //, /*, etc.)."
    ) if code_only else "You are a helpful coding assistant."

    try:
        text, _ = await _client.chat_with_fallback(
            models=[CHAT_MODEL, *FALLBACK_MODELS],
            messages=[
                {"role": "system", "content": system_msg},
                {"role": "user",   "content": prompt},
            ],
            temperature=0.2,
            max_tokens=2000,
        )
    except OpenRouterError as e:
        return f"# AI Error: {e.user_message}"

    if code_only:
        # Robustly extract the first fenced code block if present
        # (handles ```python, ```py, ``` or any language tag)
        code_block = re.search(r"```[\w+\-]*\s*(.*?)```", text, re.DOTALL)
        if code_block:
            text = code_block.group(1)

    return text.strip()



# =============================================================
# BASIC RUN
# =============================================================
@router.post("/run")
async def run(req: Request):
    data = await req.json()

    output = await asyncio.to_thread(
        run_code,
        data.get("code", ""),
        data.get("language", "python")
    )

    return {
        "success": True,
        "output": output,
        "error": "",
        "time": 0.2
    }


# =============================================================
# TERMINAL — a running program the student can type into
# (input(), scanf, cin). See start_session in code_runner.py.
# =============================================================
@router.post("/terminal/start")
async def terminal_start(req: Request):
    data = await req.json()
    r = await start_session(data.get("code", ""), data.get("language", "python"))
    if "error" in r:
        return {"success": False, "error": r["error"]}
    # session_id is None when the program already finished (or did not compile).
    return {"success": True, **r}


@router.post("/terminal/send")
async def terminal_send(req: Request):
    data = await req.json()
    r = await send_input(data.get("session_id", ""), str(data.get("input", "")))
    if r is None:
        return {"success": False, "error": "This program has already finished or timed out. Press Run again."}
    return {"success": True, **r}


@router.post("/terminal/kill")
async def terminal_kill(req: Request):
    data = await req.json()
    await stop_session(data.get("session_id", ""))
    return {"success": True}


# =============================================================
# AGENTIC AI
# =============================================================
@router.post("/agentic")
async def agentic(req: Request):
    data = await req.json()

    prompt = data.get("prompt", "")
    lang = data.get("language", "python")

    # Build an explicit code-generation prompt so the model
    # knows the target language and returns pure code.
    code_prompt = (
        f"Write a complete, runnable {lang} program that does the following:\n"
        f"{prompt}\n\n"
        f"Return ONLY the {lang} source code. No explanations."
    )
    code = await call_ai(code_prompt, code_only=True)
    output = await asyncio.to_thread(run_code, code, lang)

    return {
        "success": True,
        "code": code,
        "execution": {
            "success": True,
            "output": output,
            "error": "",
            "time": 0.3
        },
        "label": "gpt-4o-mini"
    }


# =============================================================
# GENERATE STREAM (REAL FORMAT FOR FRONTEND)
# =============================================================
@router.post("/generate/stream")
async def generate_stream(req: Request):
    data = await req.json()
    prompt = data.get("prompt", "")

    async def stream():
        # META EVENT
        yield f"data: {json.dumps({'type': 'meta', 'label': 'gpt-4o-mini'})}\n\n"

        text = await call_ai(prompt)

        # STREAM TOKENS
        for ch in text:
            yield f"data: {json.dumps({'type': 'token', 'content': ch})}\n\n"
            await asyncio.sleep(0.005)

        # DONE EVENT
        yield f"data: {json.dumps({'type': 'done'})}\n\n"

    return StreamingResponse(stream(), media_type="text/event-stream")


# =============================================================
# FIX CODE
# =============================================================
@router.post("/fix")
async def fix(req: Request):
    data = await req.json()
    code = data.get("code", "")
    lang = data.get("language", "python")

    fix_prompt = (
        f"Fix any bugs or errors in the following {lang} code. "
        f"Return ONLY the corrected source code, nothing else.\n\n{code}"
    )
    fixed = await call_ai(fix_prompt, code_only=True)

    return {
        "success": True,
        "code": fixed
    }


# =============================================================
# EXPLAIN CODE
# =============================================================
@router.post("/explain")
async def explain(req: Request):
    data = await req.json()
    code = data.get("code", "")

    explanation = await call_ai(f"Explain this code:\n{code}")

    return {
        "success": True,
        "explanation": explanation
    }


# =============================================================
# CHAT (MATCHES FRONTEND)
# =============================================================
@router.post("/chat")
async def chat(req: Request):
    data = await req.json()

    messages = data.get("messages", [])

    combined = "\n".join([m.get("content", "") for m in messages])

    reply = await call_ai(combined)

    return {
        "success": True,
        "reply": reply
    }


# =============================================================
# HEALTH
# =============================================================
@router.get("/health")
async def health():
    return {"ok": True}