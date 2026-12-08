"""The block builder without a model or a browser.

    python test_blocks.py

The parity part runs the Python port on the inputs blocks_parity.mjs gave GenZie's JavaScript
(test_data/blocks_parity.json) and expects the same answers.
"""
import asyncio
import json
import re

from app.blocks import brain
from app.blocks.canvas import canvas_text
from app.blocks.compiler import compile_know, read_line, readable_program
from app.blocks.kits import KIT_EXAMPLES, kit_for, pin_note, with_kit
from app.blocks.prompt import catalog_text, exts_used, fix_request, knowledge, parse_reply, system_prompt
from app.blocks.quality import mistakes

K = knowledge()


async def events(ev):
    pass


# ── Parity with GenZie's JavaScript ──
P = json.load(open("test_data/blocks_parity.json", encoding="utf-8"))
editor = {"catalog": json.load(open("test_data/editor_catalog.json", encoding="utf-8"))["catalog"]}
core = brain.live_catalog(K["catalog"], editor)


kits = K["kits"]
catalogs = {"core": core, **{i: with_kit(core, k) for i, k in kits.items()}}


def norm(r):
    xml = lambda s: re.sub(r' id="[^"]*"', "", s)
    return {"stacks": [xml(s) for s in r["stacks"]], "skipped": r["skipped"], "count": r["count"], "headless": r["headless"],
            "orphans": r["orphans"], "rehomed": r["rehomed"], "adopted": r["adopted"], "missing": r["missing"],
            "calls": r["calls"], "exts": r["exts"], "vars": [v["name"] for v in r["vars"]],
            "casts": [v["name"] for v in r["casts"]], "lists": [v["name"] for v in r["lists"]],
            "sprites": [s["name"] for s in r["sprites"]]}


def same(name, got, want):
    if got != want:
        if isinstance(got, str) and isinstance(want, str):
            i = next((i for i, (a, b) in enumerate(zip(got, want)) if a != b), min(len(got), len(want)))
            raise AssertionError(f"{name}: differs at {i}:\n  py: {got[max(0, i - 80):i + 80]!r}\n  js: {want[max(0, i - 80):i + 80]!r}")
        raise AssertionError(f"{name}:\n  py: {json.dumps(got)[:1500]}\n  js: {json.dumps(want)[:1500]}")


for x in P["lines"]:
    same("line " + x["line"], read_line(x["line"], catalogs[x["catalog"]], x["vars"]), x["out"])
for p in P["programs"]:
    r = compile_know(p["program"], catalogs[p["catalog"]], None)
    same("program " + p["name"], norm(r), p["result"])
    same("mistakes " + p["name"], mistakes(r), p["mistakes"])
    same("readable " + p["name"], readable_program(p["program"], catalogs[p["catalog"]]),
         "\n".join(l for l in p["readable"].split("\n") if l.strip() or True).strip("\n"))
for x in P["canvases"]:
    same("canvas " + x["name"], canvas_text(x["targets"], catalogs[x["catalog"]]), x["text"])
same("catalog text", catalog_text(core), P["catalogText"]["core"])
also = {"event_whenarduinobegin": None, **{op: "AI and Robotics kit: " + op.split("_")[1] for op in kits["intermediateKit"]["blocks"]}}
same("kit catalog text", catalog_text(catalogs["intermediateKit"], None, also), P["catalogText"]["kit"])
for x in P["kitCases"]:
    k = kit_for(x["prompt"], x["state"], kits)
    same("kit for " + x["prompt"], k["id"] if k else None, x["kit"])
for x in P["pinCases"]:
    same("pin note " + x["prompt"], pin_note(kits[x["kit"]], x["prompt"], x["program"], x["message"]), x["out"])
for x in P["replies"]:
    p = parse_reply(x["text"])
    same("reply", p, x["parsed"])
    same("exts used", exts_used(p["program"], [], core), x["exts"])
same("fix request", fix_request(["line one — not a block in this editor"], ["arduino_pin_setPinMode"],
                                catalogs["intermediateKit"], P["prompts"][0]["state"], []), P["fix"])
# STEMai's one wording change in the kit section (kits.py: the serial blocks of the Robotics kit take a port).
SERIAL = ("- Before serial print, set serial begin baudrate [9600 v] once at the start.",
          "- Before serial print, begin serial once at the start, with baudrate [9600 v].")
for x in P["prompts"]:
    kit = kit_for(x["prompt"], x["state"], kits)
    same("kit of prompt " + x["name"], kit["id"] if kit else None, x["kit"])
    # GenZie drops the kit's block list once the kit is the open board; STEMai keeps it (kits.py).
    cat = core if kit and x["state"].get("board") == kit["id"] else with_kit(core, kit)
    system, _ = system_prompt(K, x["state"], cat, x["prompt"], [], x["canvas"], kit)
    # Python reads the knowledge files with universal newlines; the JavaScript keeps their \r\n.
    same("prompt " + x["name"], system, x["system"].replace("\r\n", "\n").replace(*SERIAL))
print(f"parity ok: {len(P['lines'])} lines, {len(P['programs'])} programs, {len(P['canvases'])} AI and Robotics projects, "
      f"{len(P['prompts'])} prompts")

# ── STEMai's own checks ──

# Every taught program shape compiles, so a copied shape is never a broken one.
for p in K["patterns"]:
    r = compile_know(p["blocks"], core)
    assert r["count"] and not r["skipped"], (p["name"], r["skipped"])

# The kit examples the model is shown place in full on STEMai's own kits.
for kid, examples in KIT_EXAMPLES.items():
    for title, lines in examples:
        r = compile_know("### Sprite1\n" + "\n".join(lines), with_kit(core, K["kits"][kid]))
        assert not r["skipped"] and r["count"] >= 4, (kid, title, r["skipped"])

# Kit dropdowns are the values a project stores ([4 v], [HIGH v], [11 v]), as Blockzie's kit test projects
# write them; the menu's words (IO4, DHT11) are not choices, so a slip goes to the repair round.
robotics = with_kit(core, K["kits"]["intermediateKit"])
r = compile_know("when green flag clicked\nset pin [4 v] mode [output v]\nset digital pin [4 v] out [high v]\n"
                 "serial [0 v] print [hi] [noWarp v]\ninit DHT sensor (1) pin [15 v] model [11 v]", robotics)
xml = "".join(r["stacks"])
assert not r["skipped"], r["skipped"]
for field in ('name="PIN">4<', 'name="MODE">OUTPUT<', 'name="level">HIGH<', 'name="EOL">noWarp<', 'name="PIN">15<', 'name="MODEL">11<'):
    assert field in xml, (field, xml)
assert compile_know("when green flag clicked\nset pin [IO4 v] mode [output v]", robotics)["skipped"]

# Every kit test project the model may be shown places in full on STEMai's kit, and a kit request sees the closest.
for kid, tests in K["kit_tests"].items():
    for t in tests:
        r = compile_know("### Sprite1\n" + t["program"], with_kit(core, K["kits"][kid]))
        assert not r["skipped"] and r["count"] >= 5, (t["title"], r["skipped"])
system, _ = system_prompt(K, {"realtime": True, "boards": []}, robotics,
                          "Turn on the LED when the potentiometer is turned past half way", [], "", K["kits"]["intermediateKit"])
assert "#### Potentiometer-Based LED Control" in system and "read analog pin [34 v]" in system
canvas = [{"name": "Sprite1", "isStage": False, "blocks": {
    "a": {"opcode": "event_whenflagclicked", "next": "b", "topLevel": True, "inputs": {}, "fields": {}},
    "b": {"opcode": "arduino_pin_setDigitalOutput", "next": None, "inputs": {"LEVEL": [1, "c"]}, "fields": {"PIN": ["4", None]}},
    "c": {"opcode": "arduino_pin_menu_level", "shadow": True, "fields": {"level": ["HIGH", None]}}}}]
text = canvas_text(canvas, robotics)
assert text == "### Sprite1\nwhen green flag clicked\nset digital pin [4 v] out [HIGH v]", text   # the values the project keeps
assert 'name="PIN">4<' in "".join(compile_know(text, robotics)["stacks"])

# Real AI and Robotics kit projects, read from the canvas and compiled back with STEMai's kit list.
clean = sum(1 for x in P["canvases"] if not compile_know(canvas_text(x["targets"], robotics), robotics)["skipped"])
print(f"AI and Robotics projects that compile back with no line left out: {clean} of {len(P['canvases'])}")
assert clean >= len(P["canvases"]) * 0.8, clean

# A plain request is built from the phrase table: think and place need no model (keys unused).
st = {"realtime": True, "sprites": ["Sprite1"], "editing": "Sprite1", "boards": [], "exts": []}
out = asyncio.run(brain.think("when the flag is clicked, move 20 steps and say hello", st, {}, [], [], [], events))
assert out["instant"] and not out.get("answer") and not out["kit"], out
session = {"messages": out["messages"], "reply": out["call"]["reply"], "round": 0,
           "before": out["catalog_ops"], "effort": out["effort"]}
placed = asyncio.run(brain.place(session, st, {}, [], [], [], events))
result = placed["final"]["result"]
assert result["count"] == 3 and not result["skipped"], result
assert 'type="motion_movesteps"' in result["stacks"][0], result["stacks"]

# A student gets the same checked program as steps, nothing placed.
s = asyncio.run(brain.steps(out, st, {}, [], [], events))
assert s["program"].splitlines()[:2] == ["when green flag clicked", "move 20 steps"], s["program"]

# A model reply with a setup: pen is loaded because the program uses it (in Scratch's words), the category is dropped.
reply = parse_reply("MESSAGE\nDraws a square.\nPLAN\n- repeat 4 sides\nSETUP\nmode: realtime\nextensions: motion\n"
                    "PROGRAM\n### Sprite1\nwhen green flag clicked\npen down\nrepeat (4)\n"
                    "  move (100) steps\n  turn right (90) degrees\nend")
need = brain.setup_for(reply, st, K)
assert need["setup"]["exts"] == ["pen"] and need["ignored"] == ["motion"], need
assert brain.needs_setup(need["setup"], st)

# A kit reply: the board is set up, and a student's steps keep the kit's blocks.
kit_reply = ("MESSAGE\nPlug the LED into IO2.\nPLAN\n- blink\nSETUP\nmode: realtime\nboard: intermediateKit\nextensions: none\n"
             "PROGRAM\n### Sprite1\n" + "\n".join(["when green flag clicked", "set pin [2 v] mode [output v]", "forever",
                                                   "  set digital pin [2 v] out [HIGH v]", "  wait (1) seconds",
                                                   "  set digital pin [2 v] out [LOW v]", "  wait (1) seconds", "end"]))
need = brain.setup_for(parse_reply(kit_reply), st, K)
assert need["setup"]["board"] == "intermediateKit" and brain.needs_setup(need["setup"], st), need
kit_out = {"messages": [], "call": {"reply": kit_reply}, "effort": "none", "catalog_ops": list(robotics), "kit": "intermediateKit",
           "parsed": parse_reply(kit_reply), "setup": need["setup"], "prompt": "blink an LED on pin 87 with the robotics kit"}
s = asyncio.run(brain.steps(kit_out, st, {"described": {"event_whenflagclicked": {}, "control_forever": {}, "control_wait": {},
                                                          "math_positive_number": {}}},
                            [], [], events))
assert "set digital pin [2 v] out [HIGH v]" in s["program"] and s["setup"]["board"] == "intermediateKit", s
# The student asked for pin 87, which the kit lacks, and the model did not say so: the message says it.
assert s["message"][0] == "There is no pin 87 on the AI and Robotics kit, so I used pin 2 instead.", s["message"]

print("block builder ok")

# ── Check my program ──
# An empty canvas never asks the model.
_real_ask = brain.ask
async def _no_model(*a):
    raise AssertionError("an empty canvas must not ask the model")
brain.ask = _no_model
assert asyncio.run(brain.explain("", editor, [], [], events)) == {"empty": True}
brain.ask = _real_ask
print("check my program ok")
