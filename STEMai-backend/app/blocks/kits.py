"""The STEMbotix kits: the AI and IoT kit (iotAiKit, an Arduino Uno inside) and the AI and Robotics
kit (intermediateKit, an ESP32). Their blocks and pins come from STEMai's own Blockzie build
(knowledge/kits.json, written by kit_catalog.mjs), with dropdowns as the values a project stores
([13 v], not the menu's IO13). A request about LEDs, pins, sensors or motors is a kit program: the
model is shown that kit's blocks, its wiring and the closest of Blockzie's kit test projects
(knowledge/kit-tests.json), and told to choose its board; the page then selects the board, places
the program and opens Blockzie's Connect window.

Ported from GenZie (worker/core/kits.js); keep the two in step. Differences:
  - with_kit always lays the kit's blocks over the editor's, even once the kit is the open board:
    kits.json is read from the same Blockzie build the page runs, and its labels are tidied
    (kit_catalog.mjs), so the model and the compiler always read the same blocks.
  - the serial line in kit_text names no block, because the AI and Robotics kit's serial blocks
    take a port: serial [0 v] begin baudrate [9600 v].
"""
from __future__ import annotations

import re

# A request that names no kit and no kit is open gets this one.
DEFAULT_KIT = "iotAiKit"

NAMED = [(re.compile(r"\biot\b|internet of things", re.I), "iotAiKit"),
         (re.compile(r"\brobotics\b|\brobot(ic)? kit\b|\bintermediate kit\b", re.I), "intermediateKit")]
# Words only a program for the hardware uses. Not "board" (a game board) or "robot" (a sprite).
HARDWARE = re.compile(r"\b(leds?|pins?|gpio|sensors?|motors?|buzzers?|servos?|ultrasonic|arduino|esp32|kits?|lcd|oled|dht|"
                      r"humidity|joystick|rgb|fan|relay|potentiometer|ldr|serial monitor|seven[- ]segment|4[- ]digit)\b", re.I)


def kit_for(prompt: str, st: dict, kits: dict):
    """The kit a request is for, or None for a Scratch program."""
    if not kits:
        return None
    for rx, kid in NAMED:
        if rx.search(prompt) and kid in kits:
            return kits[kid]
    if st and st.get("board") in kits:
        return kits[st["board"]]
    return kits.get(DEFAULT_KIT) if HARDWARE.search(prompt) else None


def with_kit(catalog: dict, kit) -> dict:
    """The catalog with the kit's blocks laid over the editor's (see the module notes)."""
    return {**catalog, **kit["blocks"]} if kit else catalog


NOTES = {
    "iotAiKit": [
        "- Digital pins are 0 to 13 (13 is the LED on the board) and analog pins A0 to A7. Pins 0 and 1 carry the USB serial, so leave them free."],
    "intermediateKit": [
        "- A pin is written as its number: [13 v] for the board's IO13. Analog read works on the pins its block lists, from 0 to 4095.",
        # The menus list them, but on the ESP32 they are wired to its flash memory: using one can freeze the kit.
        "- Never use pins 6 to 11, even though the pin menus list them: they belong to the ESP32's memory and the kit stops working.",
        "- The motor block drives two motors at once, each with its own direction: both forward drives forward, "
        "one forward and the other reverse turns, both stop stops.",
        # How Blockzie's own kit test projects read and write each part (knowledge/kit-tests.json).
        "- Reading and writing the kit's parts, as Blockzie's own kit test projects do:",
        "  - A light, LED or buzzer: set pin [4 v] mode [output v] once, then set digital pin [4 v] out [HIGH v] or [LOW v].",
        "  - A push button or push-to-lock switch: set pin [25 v] mode [input v] once, then (read digital pin [25 v]) is 1 while it is pressed or on.",
        "  - An IR, flame or magnetic sensor: (read digital pin [4 v]) is 0 while it detects something.",
        "  - A potentiometer, moisture sensor or LDR light sensor: (read analog pin [34 v]) gives 0 to 4095; compare it with a middle value such as 2000.",
        "  - The DHT11 temperature sensor: init DHT sensor (1) pin [5 v] model [11 v] once, then (DHT (1) read temperature [c v]).",
        "  - The ultrasonic sensor: TRIG on 17 and ECHO on 16; the read gives the distance in cm.",
        "  - The 4-digit display: init 4-digit clock display pin DIO [21 v] CLK [22 v] and set its brightness once, then show number ().",
        "  - Keep a reading in a variable (set [value v] to (read …)), then use the variable in if and show number."],
}

# Small programs in the kit's own blocks, checked against its block list (test_blocks.py).
KIT_EXAMPLES = {
    "iotAiKit": [
        ("Blink the LED on pin 13 every second", [
            "when green flag clicked",
            "set pin [13 v] mode [output v]",
            "forever",
            "  set digital pin [13 v] out [high v]",
            "  wait (1) seconds",
            "  set digital pin [13 v] out [low v]",
            "  wait (1) seconds",
            "end"]),
        ("Print the distance from the ultrasonic sensor every half second", [
            "when green flag clicked",
            "serial begin baudrate [9600 v]",
            "forever",
            "  serial print (ultrasonic sensor pin TRIG [8 v] ECHO [12 v] read distance [cm v]) [warp v]",
            "  wait (0.5) seconds",
            "end"])],
    "intermediateKit": [
        ("Drive forward, turn when something is closer than 20 cm", [
            "when green flag clicked",
            "forever",
            "  if <(ultrasonic sensor pin TRIG [17 v] ECHO [16 v] read distance [cm v]) < (20)> then",
            "    dcmotor [M1 v] direction [forward v] motor [M2 v] direction [reverse v]",
            "  else",
            "    dcmotor [M1 v] direction [forward v] motor [M2 v] direction [forward v]",
            "  end",
            "end"])],
}


def _kit_pins(kit: dict) -> set:
    """The pins the kit's blocks offer, as written in a program ('13', 'A0')."""
    return {str(v).upper() for b in kit["blocks"].values() for n, ch in (b.get("choices") or {}).items() if "PIN" in n for v in ch}


def pin_note(kit, prompt: str, program: str, message: list) -> list:
    """MESSAGE with a pin the student asked for that the kit does not have ("pin 87") named first, when
    the model left it out: the prompt asks for that sentence, but a model sometimes skips it."""
    if not kit:
        return message
    pins, said, gone = _kit_pins(kit), " ".join(message), None
    for m in re.finditer(r"\b(?:pin|io|gpio)\s*#?\s*(a?\d+)\b", prompt, re.I):
        p = m.group(1).upper()
        if p not in pins and not re.search(r"\b" + p + r"\b", said, re.I):
            gone = p
            break
    if not gone:
        return message
    used = re.search(r"\bpin \[(\w+) v\]", str(program), re.I)
    return [f"There is no pin {gone} on the {kit['name']}" + (f", so I used pin {used.group(1)} instead." if used else ".")] + message


def kit_text(kit: dict, tests=None) -> str:
    """What the model is told about the kit: which board to choose, how the program starts, its pins, and
    examples. `tests`: the kit test projects closest to the request, shown after the kit's own examples."""
    parts = [c["name"] for c in kit["categories"] if c.get("blocks") and not re.fullmatch(r"pin|serial|data|sensor", c["id"])]
    examples = ([f"#### {x[0]}\n" + "\n".join(x[1]) for x in KIT_EXAMPLES.get(kit["id"], [])]
                + [f"#### {t['title']}\n{t['description']}\n\n{t['program']}" for t in tests or []])
    lines = [
        f"## The {kit['name']}", "",
        f"This request is for the STEMbotix {kit['name']} ({kit['chip']} inside). Under SETUP write board: {kit['id']}"
        ", and use only the blocks listed for it below.",
        "- Mode realtime (the usual one): the kit stays connected to the computer and the program runs from the editor. "
        "It starts with when green flag clicked, under the heading of the open sprite, and can mix the kit with sprites, keys and say.",
        "- Mode upload, only when the student asks to upload it or to run it without the computer: it starts with when Arduino begin "
        "instead, and sprites, the stage, keys, say and sounds do nothing.",
        "- Write every dropdown with its choice inside it, such as [13 v], [high v], [M1 v]. The list in brackets after a block "
        "in the block list only shows its choices: never copy it into the program.",
        "- Before serial print, begin serial once at the start, with baudrate [9600 v].",
        "- wait () seconds is the delay: a blink is on, wait, off, wait, inside forever.",
        f"- The kit's parts have their own blocks: {', '.join(parts)}. Use a part's block rather than raw pins when there is one, with the pins it lists.",
    ]
    lines += NOTES.get(kit["id"], [])
    lines += [f"- A pin the student names that the {kit['name']} does not have (such as pin 87), or that the part's block "
              "does not list, is never written: use a listed pin that fits the part, and start MESSAGE by saying so, such as "
              f'"There is no pin 87 on the {kit["name"]}, so I used pin 13 instead."',
              "- In MESSAGE, tell the student what to plug into which pin or port."]
    if examples:
        lines += ["", f"### Examples in the {kit['name']}'s blocks", "", "\n\n".join(examples)]
    return "\n".join(lines)
