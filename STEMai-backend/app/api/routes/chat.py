import json
import logging

from fastapi import APIRouter, Depends, HTTPException

from app.models.schemas import ChatReq
from app.core.config import (
    CHAT_MODEL,
    VISION_MODEL,
    FALLBACK_MODELS,
    VISION_FALLBACK_MODELS,
)
from app.core.auth import get_current_user

from app.tutor_orchestrator import build_messages, postprocess_with_rules
from app.storage import get_progress, save_progress
from app.voice_pipeline import tts_speak_mp3, b64
from app.core.utils import _fast_voice_text, _pick_voice
from app.router_openrouter import OpenRouterClient, OpenRouterError

log = logging.getLogger(__name__)

router = APIRouter()
router_client = OpenRouterClient()


@router.post("/chat")
async def chat(req: ChatReq, user=Depends(get_current_user)):
    user_id = user["id"]
    has_image = bool(req.image_data_url)
    log.info("chat user=%s image=%s voice=%s", user_id, has_image, req.want_voice)

    latest_messages = build_messages(req.text, req.image_data_url)
    system_message = latest_messages[0]
    current_user_message = latest_messages[-1]

    history_messages = [
        {"role": m.role, "content": m.content}
        for m in (req.messages or [])
        if m.role in ("user", "assistant") and m.content
    ][-6:]

    messages = [system_message, *history_messages, current_user_message]

    if has_image:
        messages.append({
            "role": "system",
            "content": (
                "If an image is present, include a final line: META_JSON:{...} "
                "with keys: board, has_common_gnd, sensor_voltage, uses_adc_pin, "
                "uses_pwm_pin, breadboard_rails_connected. Use true/false/null."
            )
        })

    if has_image:
        models = [VISION_MODEL, *VISION_FALLBACK_MODELS]
    else:
        models = [CHAT_MODEL, *FALLBACK_MODELS]

    try:
        answer, model_used = await router_client.chat_with_fallback(
            models=models, messages=messages, temperature=0.4
        )
        log.info("chat answered by %s", model_used)
    except OpenRouterError as e:
        # An image request can still be answered without vision — try text-only
        # before giving up, then surface the real reason.
        if has_image:
            try:
                fallback_latest = build_messages(
                    req.text + "\n\n(If you cannot see the image, tell me what you see.)",
                    image_data_url=None,
                )
                answer, model_used = await router_client.chat_with_fallback(
                    models=[CHAT_MODEL, *FALLBACK_MODELS],
                    messages=[fallback_latest[0], *history_messages, fallback_latest[-1]],
                    temperature=0.4,
                )
                answer += "\n\n⚠️ I couldn't read the image via the vision model."
            except OpenRouterError as e2:
                log.error("chat failed (text fallback) status=%s: %s", e2.status, e2)
                raise HTTPException(status_code=e2.client_status, detail=e2.user_message)
        else:
            log.error("chat failed status=%s: %s", e.status, e)
            raise HTTPException(status_code=e.client_status, detail=e.user_message)

    meta = None
    if "META_JSON:" in answer:
        try:
            text_part, meta_part = answer.rsplit("META_JSON:", 1)
            answer = text_part.strip()
            meta = json.loads(meta_part.strip())
        except Exception as e:
            log.warning("failed to parse META_JSON: %r", e)
            meta = None

    rules_text = postprocess_with_rules(meta)
    if rules_text:
        answer = answer + "\n\n" + rules_text

    prog = get_progress(user_id) or {}
    prog.setdefault("history", [])
    prog["history"].append({"q": req.text[:300], "has_image": has_image})
    prog["history"] = prog["history"][-30:]
    save_progress(user_id, prog)

    audio_b64 = None
    audio_mime = None
    if req.want_voice:
        try:
            mp3_bytes = await tts_speak_mp3(
                _fast_voice_text(answer), voice=_pick_voice(req.voice_lang)
            )
            audio_b64 = b64(mp3_bytes)
            audio_mime = "audio/mpeg"
        except Exception as e:
            log.warning("voice generation failed: %r", e)

    return {
        "text": answer,
        "meta": meta,
        "audio_reply_base64": audio_b64,
        "audio_mime": audio_mime,
    }
