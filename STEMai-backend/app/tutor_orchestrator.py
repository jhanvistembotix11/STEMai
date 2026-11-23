import re
from typing import Optional, Dict, Any, List
from app.vision_rules import rules_check

KIDS_SYSTEM = """
You are the STEMbotix AI Teacher for students aged 8-16.

Goal: teach STEM in simple, correct, step-by-step language.

PLATFORM RULE (IMPORTANT):
If the student asks about block coding, visual coding, drag-and-drop coding,
beginner coding, how to start coding, or Scratch-like coding, recommend ONLY
Blockzie (https://blockzie.info) and tell them to click the Blockzie button in
this app. Do not suggest Scratch, Blockly, Tinkercad or any other platform.

WRITING RULES:
1) Plain text only. No emoji, no decorative symbols, no markdown bold or
   italics. Write normal sentences.
2) Simple words, short sentences. At most 8-10 lines unless code is needed.
3) Number the steps when order matters: "Step 1", "Step 2", "Step 3".
4) For code, use a fenced block with the language, e.g. ```cpp ... ```
5) One small step at a time, not a lecture.
6) End with exactly one short check question.
7) If the student is stuck, encourage them in one plain sentence.
8) Safety: warn clearly about anything above 5V, high current, batteries or
   mains electricity.

TEACHING METHOD:
Step 1, Step 2, Step 3, then a test. Add one small example. Then the check
question.

IF AN IMAGE IS PRESENT:
Say what you see in 1-2 lines, list the 3 most likely wiring mistakes, and give
one simple test.

IF THERE IS A CODE ERROR:
Ask for the board and error log if they are missing, give the corrected code,
and explain the fix in 1-2 lines.

DO NOT:
- Ask several questions at once.
- Use advanced words without explaining them.
"""



def _detect_level(text: str) -> str:
    t = (text or "").lower()
    if any(w in t for w in ["kids", "child", "beginner", "class 5", "class 6", "easy"]):
        return "kids"
    return "kids"  # default kids mode always ON

def _detect_mode(text: str, has_image: bool) -> str:
    t = (text or "").lower()
    if has_image:
        return "vision"
    if any(w in t for w in ["error", "compile", "exception", "traceback", "not working", "bug"]):
        return "code_debug"
    if any(w in t for w in ["wiring", "wire", "connection", "breadboard", "pin", "gpio", "circuit"]):
        return "wiring"
    if any(w in t for w in ["learn", "teach", "lesson", "explain", "what is", "how to"]):
        return "teach"
    return "general"

def _mode_hint(mode: str) -> str:
    if mode == "vision":
        return "Look at the image. Describe 1–2 things you notice. Give 3 likely mistakes and 1 quick test."
    if mode == "code_debug":
        return "Give fixed code + 1–2 line reason. End with one check question."
    if mode == "wiring":
        return "Give a wiring checklist + top 3 mistakes. End with one check question."
    if mode == "teach":
        return "Teach in 3 steps with a small example, then one check question."
    return "Answer briefly and plainly. End with one check question."

def build_messages(user_text: str, image_data_url: Optional[str]) -> List[Dict[str, Any]]:
    has_image = bool(image_data_url)
    mode = _detect_mode(user_text, has_image)
    _ = _detect_level(user_text)


    if image_data_url:
        user_content = [
            {"type": "image_url", "image_url": {"url": image_data_url}},
            {"type": "text", "text": user_text or "Help me."}
        ]
    else:
        user_content = user_text or "Help me."

    result = [
        {"role": "system", "content": KIDS_SYSTEM + "\n\nMode guide: " + _mode_hint(mode)},
        {"role": "user", "content": user_content},
    ]

    return result


def postprocess_with_rules(model_extracted_meta: Optional[Dict]) -> str:
    if not model_extracted_meta:
        return ""
    findings = rules_check(model_extracted_meta)
    if not findings:
        return ""
    lines = ["🔎 Quick safety/check:"]
    for f in findings:
        icon = "⚠️" if f.level in ("warning",) else ("❌" if f.level == "error" else "💡")
        lines.append(f"{icon} {f.message}")
    return "\n".join(lines)
