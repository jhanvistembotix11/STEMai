from fastapi import APIRouter, File, UploadFile, Depends
from app.voice_pipeline import stt_transcribe, tts_speak_mp3, b64
from app.tutor_orchestrator import build_messages
from app.core.config import CHAT_MODEL, FALLBACK_MODELS
from app.router_openrouter import OpenRouterClient, OpenRouterError
from app.core.auth import get_current_user
router_client = OpenRouterClient()
from app.core.utils import _fast_voice_text, _pick_voice
router = APIRouter()

@router.post("/voice")
async def voice(audio: UploadFile = File(...), lang: str = "en", user=Depends(get_current_user)):
    user_id = user["id"]
    
    audio_bytes = await audio.read()

    try:
        user_text = stt_transcribe(audio_bytes)
    except Exception as e:
        return {"text": f"❌ STT failed: {str(e)}", "audio_reply_base64": None}

    if not user_text:
        return {"text": "⚠️ I couldn’t hear clearly. Please try again.", "audio_reply_base64": None}

    messages = build_messages(user_text, image_data_url=None)
    try:
        answer, _ = await router_client.chat_with_fallback(
            models=[CHAT_MODEL, *FALLBACK_MODELS], messages=messages, temperature=0.4
        )
    except OpenRouterError as e:
        return {"text": e.user_message, "audio_reply_base64": None}

    try:
        voice_text = _fast_voice_text(answer, max_chars=240)
        mp3_bytes = await tts_speak_mp3(voice_text, voice=_pick_voice(lang))
        return {
            "heard_text": user_text,
            "text": answer,
            "audio_reply_base64": b64(mp3_bytes),
            "audio_mime": "audio/mpeg"
        }
    except Exception as e:
        return {"text": f"{answer}\n\n TTS failed: {str(e)}", "audio_reply_base64": None}
