# =============================================================
#  app/api/routes/esp32_simulator.py
#  STEMbotix ESP32 Virtual Lab — Production Backend Router
#  Handles: /api/sim_ai · /api/sim
#
#  Response contract (frontend expects):
#  { "project": {
#      "title": str, "description": str,
#      "difficulty": "Beginner|Intermediate|Advanced",
#      "hardware_suggestion": str,
#      "steps": [str, ...],
#      "components": [{"type": str, "x": int, "y": int}, ...],
#      "connections": [
#        {"from": {"type": str, "pin": str, "index": int},
#         "to":   {"type": str, "pin": str, "index": int}}, ...
#      ],
#      "code": str
#  }}
# =============================================================

from __future__ import annotations

import json
import logging
import os
import re
from typing import Optional


from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from app.core.config import CHAT_MODEL, FALLBACK_MODELS
from app.router_openrouter import OpenRouterClient, OpenRouterError

logger = logging.getLogger("stembotix.simulator")
_client = OpenRouterClient()

# ── Router ───────────────────────────────────────────────────
router = APIRouter(tags=["esp32-simulator"])

# ── Config ───────────────────────────────────────────────────
SITE_URL           = os.getenv("SITE_URL", "https://stembotix-ai.vercel.app").strip()
SIM_MODEL          = os.getenv("SIM_MODEL", CHAT_MODEL)


# =============================================================
#  VALID COMPONENT CATALOGUE (must match frontend COMPONENT_DEFS)
# =============================================================

COMPONENT_CATALOGUE = {
    "esp32": {
        "desc": "ESP32 microcontroller (always include exactly 1)",
        "pins": ["3V3","EN","VP","VN","34","35","32","33","25","26","27","14","12",
                 "GND1","23","22","TX","RX","GND2","21","19","18","5","17","16","4"],
    },
    "led_red":      {"desc": "Red LED", "pins": ["anode", "cathode"]},
    "led_green":    {"desc": "Green LED", "pins": ["anode", "cathode"]},
    "led_blue":     {"desc": "Blue LED", "pins": ["anode", "cathode"]},
    "resistor":     {"desc": "330Ω resistor (use with LEDs)", "pins": ["p1", "p2"]},
    "button":       {"desc": "Push button", "pins": ["p1", "p2"]},
    "buzzer":       {"desc": "Passive buzzer", "pins": ["pos", "neg"]},
    "servo":        {"desc": "Servo motor (SG90)", "pins": ["sig", "vcc", "gnd"]},
    "potentiometer":{"desc": "Rotary potentiometer", "pins": ["vcc", "out", "gnd"]},
    "ldr":          {"desc": "Light-dependent resistor", "pins": ["p1", "p2"]},
    "ultrasonic":   {"desc": "HC-SR04 ultrasonic distance sensor", "pins": ["vcc","trig","echo","gnd"]},
    "dht11":        {"desc": "DHT11 temperature & humidity sensor", "pins": ["vcc","data","gnd"]},
    "motor":        {"desc": "DC motor", "pins": ["pos", "neg"]},
}

VALID_TYPES = set(COMPONENT_CATALOGUE.keys())

# Suggested canvas layout positions by component type
LAYOUT_GRID = {
    "esp32":        {"x": 300, "y": 100},
    "led_red":      {"x": 80,  "y": 80},
    "led_green":    {"x": 80,  "y": 160},
    "led_blue":     {"x": 80,  "y": 240},
    "resistor":     {"x": 160, "y": 100},
    "button":       {"x": 80,  "y": 320},
    "buzzer":       {"x": 80,  "y": 400},
    "servo":        {"x": 540, "y": 150},
    "potentiometer":{"x": 80,  "y": 480},
    "ldr":          {"x": 80,  "y": 480},
    "ultrasonic":   {"x": 540, "y": 250},
    "dht11":        {"x": 540, "y": 350},
    "motor":        {"x": 540, "y": 450},
}


# =============================================================
#  OPENROUTER
# =============================================================

async def _chat_json(
    messages: list,
    max_tokens: int = 2500,
    temperature: float = 0.1,
) -> tuple[Optional[dict], Optional[str]]:
    """Call OpenRouter and return (parsed_dict, error)."""
    try:
        raw, _ = await _client.chat_with_fallback(
            models=[SIM_MODEL, *FALLBACK_MODELS],
            messages=messages,
            temperature=temperature,
            max_tokens=max_tokens,
            # Small free models sometimes write broken JSON: skip to the next model, not fail.
            accept=lambda text: _parse_json_response(text) is not None,
        )
        return _parse_json_response(raw), None
    except OpenRouterError as e:
        logger.warning("simulator llm failed status=%s: %s", e.status, e)
        return None, e.user_message


def _parse_json_response(text: str) -> Optional[dict]:
    """Extract JSON from model response, strip markdown fences."""
    # Try direct parse first
    try:
        return json.loads(text.strip())
    except Exception:
        pass

    # Strip ```json ... ``` fences
    m = re.search(r"```(?:json)?\s*([\s\S]+?)```", text)
    if m:
        try:
            return json.loads(m.group(1).strip())
        except Exception:
            pass

    # Last attempt: find first { ... } block
    m2 = re.search(r"\{[\s\S]+\}", text)
    if m2:
        try:
            return json.loads(m2.group(0))
        except Exception:
            pass

    return None


# =============================================================
#  SYSTEM PROMPT
# =============================================================

_COMPONENT_CATALOGUE_STR = "\n".join(
    f'  "{k}": pins={v["pins"]}  — {v["desc"]}'
    for k, v in COMPONENT_CATALOGUE.items()
)

SYSTEM_PROMPT = f"""You are an expert ESP32 hardware design AI for STEMbotix Virtual Lab.

Your task: given a project prompt, return a SINGLE valid JSON object (no markdown, no prose).

JSON schema:
{{
  "title":              "Short project title",
  "description":        "1-2 sentence project overview",
  "difficulty":         "Beginner" | "Intermediate" | "Advanced",
  "hardware_suggestion":"Real component names for physical build",
  "steps":              ["Step 1...", "Step 2...", "Step 3..."],
  "components": [
    {{"type": "<component_type>", "x": <int>, "y": <int>}},
    ...
  ],
  "connections": [
    {{
      "from": {{"type": "<comp_type>", "pin": "<pin_id>", "index": <0-based int>}},
      "to":   {{"type": "<comp_type>", "pin": "<pin_id>", "index": <0-based int>}}
    }},
    ...
  ],
  "code": "<complete ESP32 Arduino .ino code as single string with \\n line breaks>"
}}

VALID component types and their pin IDs:
{_COMPONENT_CATALOGUE_STR}

RULES:
1. Always include exactly one "esp32" component.
2. Index = 0-based order of that type in the components array (first led_red is index 0, second is index 1).
3. LEDs MUST connect: anode → resistor.p1, resistor.p2 → esp32 GPIO, cathode → esp32.GND1.
4. All sensor VCC → esp32.3V3, all sensor GND → esp32.GND1 or esp32.GND2.
5. Code must be a complete, compilable Arduino sketch. Use \\n for newlines inside the JSON string.
   Use only GPIO numbers from the esp32 pin list above (GPIO 2 is NOT on this board), and the
   same pin numbers in the code as in "connections". Pin ids are exactly as listed: a resistor's
   pins are "p1" and "p2".
6. Keep x/y positions sensible: esp32 at ~(300,100), components spread around it.
7. Return ONLY the JSON object. No markdown, no explanation outside the JSON.
"""


# =============================================================
#  VALIDATION & REPAIR
# =============================================================

def _validate_and_repair(project: dict, prompt: str) -> dict:
    """Sanitize the AI response to match frontend expectations."""

    # Ensure required keys exist
    project.setdefault("title", prompt[:60])
    project.setdefault("description", "AI-generated ESP32 project.")
    project.setdefault("difficulty", "Beginner")
    project.setdefault("hardware_suggestion", "ESP32 dev board + components")
    project.setdefault("steps", ["Wire components as shown", "Upload code", "Test your project"])
    project.setdefault("components", [])
    project.setdefault("connections", [])
    project.setdefault("code", "")

    # Validate component types — drop unknowns
    valid_components = []
    for comp in project["components"]:
        if comp.get("type") in VALID_TYPES:
            # Apply default canvas position if missing
            default_pos = LAYOUT_GRID.get(comp["type"], {"x": 100, "y": 100})
            comp.setdefault("x", default_pos["x"])
            comp.setdefault("y", default_pos["y"])
            # Ensure coordinates are integers
            comp["x"] = int(comp.get("x") or default_pos["x"])
            comp["y"] = int(comp.get("y") or default_pos["y"])
            valid_components.append(comp)
        else:
            logger.warning(f"Simulator: dropping unknown component type '{comp.get('type')}'")

    # Ensure esp32 is present
    if not any(c["type"] == "esp32" for c in valid_components):
        valid_components.insert(0, {"type": "esp32", "x": 300, "y": 100})

    project["components"] = valid_components

    # Validate connections — drop those referencing missing types
    present_types = {c["type"] for c in valid_components}
    valid_conns = []
    for conn in project.get("connections", []):
        f = conn.get("from", {})
        t = conn.get("to", {})
        # Models often name pins their own way (resistor "a"/"b", "GPIO19", "GND"): map them first.
        for end in (f, t):
            if isinstance(end, dict) and end.get("pin") is not None:
                end["pin"] = _pin_alias(end.get("type"), end["pin"])
        if (f.get("type") in present_types and t.get("type") in present_types
                and f.get("pin") and t.get("pin")):
            # Validate pin IDs
            f_pins = COMPONENT_CATALOGUE.get(f["type"], {}).get("pins", [])
            t_pins = COMPONENT_CATALOGUE.get(t["type"], {}).get("pins", [])
            if f["pin"] in f_pins and t["pin"] in t_pins:
                conn["from"]["index"] = int(f.get("index") or 0)
                conn["to"]["index"]   = int(t.get("index") or 0)
                valid_conns.append(conn)
            else:
                logger.warning(f"Simulator: dropping connection with invalid pin: {f} → {t}")
    project["connections"] = valid_conns
    _complete_leds(project)

    return project


# ── Repair helpers ──────────────────────────────────────────────────────

_TWO_PIN = {"resistor", "button", "ldr"}          # pins p1, p2 (the motor's are pos, neg)


def _pin_alias(ctype: str, pin) -> str:
    """The catalogue's name for a pin a model named its own way, else the pin unchanged."""
    p = str(pin).strip()
    low = p.lower()
    if ctype in _TWO_PIN:
        return {"a": "p1", "b": "p2", "1": "p1", "2": "p2", "in": "p1", "out": "p2"}.get(low, p)
    if ctype == "esp32":
        if low in ("gnd", "ground"):
            return "GND1"
        if low in ("3.3v", "3v3", "vcc", "3.3"):
            return "3V3"
        m = re.fullmatch(r"(?:gpio|io|d|pin)\s*(\d+)", low)
        return m.group(1) if m else p
    if ctype and ctype.startswith("led_"):
        return {"+": "anode", "-": "cathode", "a": "anode", "k": "cathode", "c": "cathode"}.get(low, p)
    if ctype in ("buzzer", "motor"):
        return {"+": "pos", "-": "neg", "gnd": "neg", "p1": "pos", "p2": "neg", "a": "pos", "b": "neg"}.get(low, p)
    if ctype == "potentiometer":
        return {"sig": "out", "signal": "out", "wiper": "out"}.get(low, p)
    return p


def _output_pins(code: str) -> list[str]:
    """The GPIO numbers the sketch sets as OUTPUT, in order: pinMode(13, OUTPUT), or a name that
    #define / int / const int gives a number."""
    names = dict(re.findall(r"#define\s+(\w+)\s+(\d+)\b", code))
    names.update(dict(re.findall(r"\b(?:const\s+)?(?:int|byte|uint8_t)\s+(\w+)\s*=\s*(\d+)\s*;", code)))
    pins = []
    for arg in re.findall(r"pinMode\s*\(\s*(\w+)\s*,\s*OUTPUT\s*\)", code):
        n = arg if arg.isdigit() else names.get(arg)
        if n and n not in pins:
            pins.append(n)
    return pins


def _complete_leds(project: dict) -> None:
    """Finishes LED circuits a model left half-wired: anode → resistor → GPIO, cathode → GND.

    The GPIO is the one the sketch drives, so the wiring matches the code. Nothing is guessed:
    if the code's pin is not on the board, the LED is left for the student's Check Wiring."""
    conns, comps = project["connections"], project["components"]
    gpio_ok = set(COMPONENT_CATALOGUE["esp32"]["pins"]) - {"3V3", "EN", "VP", "VN", "TX", "RX", "GND1", "GND2"}
    free_pins = [p for p in _output_pins(project.get("code") or "") if p in gpio_ok]

    def ends(ctype, idx, pin):
        """The other ends of every wire on this pin."""
        out = []
        for c in conns:
            for a, b in ((c["from"], c["to"]), (c["to"], c["from"])):
                if a["type"] == ctype and a.get("index", 0) == idx and a["pin"] == pin:
                    out.append(b)
        return out

    def wire(a, b):
        conns.append({"from": a, "to": b})

    for ctype in ("led_red", "led_green", "led_blue"):
        leds = [c for c in comps if c["type"] == ctype]
        for idx in range(len(leds)):
            led = {"type": ctype, "pin": "anode", "index": idx}
            # Pins this LED's anode already reaches (directly or through a resistor).
            reached, open_res = [], None
            for peer in ends(ctype, idx, "anode"):
                if peer["type"] == "esp32":
                    reached.append(peer["pin"])
                elif peer["type"] == "resistor":
                    other = "p2" if peer["pin"] == "p1" else "p1"
                    far = [e for e in ends("resistor", peer.get("index", 0), other) if e["type"] == "esp32"]
                    if far:
                        reached.append(far[0]["pin"])
                    else:
                        open_res = {"type": "resistor", "pin": other, "index": peer.get("index", 0)}
            for p in reached:
                if p in free_pins:
                    free_pins.remove(p)
            if not reached and free_pins:
                gpio = {"type": "esp32", "pin": free_pins.pop(0), "index": 0}
                if open_res:
                    wire(open_res, gpio)
                elif not ends(ctype, idx, "anode"):
                    wire(led, gpio)
                logger.info("Simulator: completed %s[%d] anode → GPIO %s", ctype, idx, gpio["pin"])
            if not ends(ctype, idx, "cathode"):
                wire({"type": ctype, "pin": "cathode", "index": idx}, {"type": "esp32", "pin": "GND1", "index": 0})
                logger.info("Simulator: completed %s[%d] cathode → GND1", ctype, idx)


# =============================================================
#  ROUTES
# =============================================================

@router.post("/api/sim_ai")
async def sim_ai(request: Request):
    data   = await request.json()
    prompt = (data.get("prompt") or "").strip()
    mode   = (data.get("mode") or "agent_build").strip()

    if not prompt:
        return JSONResponse({"error": "prompt required"}, status_code=400)

    # ── mode: agent_build — full structured project ───────────
    if mode == "agent_build":
        messages = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user",   "content": f"Build this project: {prompt}"},
        ]

        project_data, err = await _chat_json(messages)

        if err:
            return JSONResponse({"error": err}, status_code=500)

        if not project_data:
            return JSONResponse(
                {"error": "AI returned invalid JSON. Try a simpler prompt."},
                status_code=502,
            )

        project = _validate_and_repair(project_data, prompt)

        logger.info(
            f"Simulator agent_build: '{prompt[:60]}' → "
            f"{len(project['components'])} components, "
            f"{len(project['connections'])} connections"
        )

        return JSONResponse({"project": project})

    # ── mode: chat — freeform Q&A about the simulator ─────────
    elif mode == "chat":
        text = prompt
        messages = [
            {
                "role": "system",
                "content": (
                    "You are an ESP32 hardware expert and electronics tutor. "
                    "Answer student questions clearly and concisely."
                ),
            },
            {"role": "user", "content": text},
        ]
        try:
            reply, _ = await _client.chat_with_fallback(
                models=[SIM_MODEL, *FALLBACK_MODELS],
                messages=messages,
                temperature=0.3,
                max_tokens=800,
            )
            return JSONResponse({"reply": reply})
        except OpenRouterError as e:
            logger.warning("simulator qa failed status=%s: %s", e.status, e)
            return JSONResponse({"error": e.user_message}, status_code=e.client_status)

    else:
        return JSONResponse({"error": f"Unknown mode: {mode}"}, status_code=400)


# Alias — frontend also calls /api/sim in some places
@router.post("/api/sim")
async def sim_alias(request: Request):
    return await sim_ai(request)