"""Reasoning mistakes that stop a placed program working, worded for the model: place() sends them to
the repair round with the compile problems (knowledge/BEHAVIOUR.md and the prompt's checklist teach
the same rules up front). Each is a mistake real builds made; a correct program never trips one.

Ported from GenZie (worker/core/quality.js mistakes() and what it uses); keep the two in step.
GenZie's quality score and lint only feed its traces and cache, which STEMai does not have.
"""
from __future__ import annotations

import re


def contents_types(result: dict) -> list[str]:
    """Every block type in a compiled program, nested ones and reporters included."""
    xml = "".join(result["stacks"]) if result else ""
    return list(dict.fromkeys(re.findall(r'<block type="([^"]+)"', xml)))


def _each_call(result: dict):
    """Every block a compiled program placed, nested reporters included."""
    def walk(lst):
        for c in lst:
            yield c
            yield from walk([a["call"] for a in c["args"].values() if a.get("call")])
    yield from walk((result or {}).get("calls") or [])


def _uniq(lst: list) -> list:
    return list(dict.fromkeys(lst))


# Blocks only a sprite has: the stage cannot move, draw, speak, hide, be touched or be clicked.
SPRITE_ONLY = re.compile(r"(motion_|pen_(?!clear$)|looks_(say|think|show|hide|changesizeby|setsizeto|switchcostumeto|nextcostume|"
                         r"gotofrontback|goforwardbackwardlayers)|sensing_(touchingobject|touchingcolor|coloristouchingcolor|distanceto)|"
                         r"control_(start_as_clone|delete_this_clone)|event_whenthisspriteclicked$)")
# Reporters a model writes as plain text by mistake: `say [answer]` says the word "answer".
REPORTER_WORDS = ["answer", "x position", "y position", "timer", "mouse x", "mouse y", "loudness", "username", "direction", "costume number"]
# Slots that take a typed value (not a dropdown or a name).
VALUE_SLOT = re.compile(r"(MESSAGE|STRING\d?|NUM\d?|VALUE|STEPS|X|Y|DX|DY|SECS|DEGREES|TIMES|OPERAND\d|CHANGE|SIZE|DIRECTION|"
                        r"DURATION|ITEM|INDEX|FROM|LETTER|QUESTION)")


def mistakes(result: dict) -> list[str]:
    if not result or not result.get("count"):
        return []
    out, set_, sent, heard, types = [], {}, {}, {}, contents_types(result)

    def put(m, name):
        m[str(name).lower()] = str(name)

    for c in _each_call(result):
        for n, a in c["args"].items():
            if a.get("name") is None:
                continue
            if n == "VARIABLE":
                put(set_, a["name"])
            elif n == "BROADCAST_INPUT":
                put(sent, a["name"])
            elif n == "BROADCAST_OPTION" and c["op"] == "event_whenbroadcastreceived":
                put(heard, a["name"])
    for c in _each_call(result):
        for n, a in c["args"].items():
            t = str(a["str"]).strip().lower() if a.get("str") is not None else None
            if t is None or not VALUE_SLOT.fullmatch(n):
                continue
            if t in REPORTER_WORDS:
                out.append(f"A slot holds the text [{a['str']}], so it shows that word. To use the value, put the reporter block ({t}) in the slot.")
            elif len(t) > 1 and t in set_:
                out.append(f"A slot holds the text [{a['str']}], so it shows that word, not the variable. Put the variable reporter ({set_[t]}) in the slot.")
    for s in result.get("sprites") or []:
        ops = [c["op"] for c in s.get("calls") or []]
        if re.fullmatch(r"stage|backdrop", str(s["name"]), re.I):
            bad = _uniq([op for op in ops if SPRITE_ONLY.match(op)])
            if bad:
                out.append(f"Under ### Stage the program uses {', '.join(bad)}. The stage cannot move, draw, say, "
                           "show or hide, or be touched or clicked: put those scripts under a sprite's heading.")
        if "event_whenthisspriteclicked" in ops and "looks_hide" in ops and "looks_show" not in ops:
            out.append(f"{s['name'] or 'The open sprite'} hides and never shows again, but it waits to be clicked: "
                       "a hidden sprite cannot be clicked. Show it when it should be clicked.")
    if result.get("rehomed") or result.get("orphans"):
        out.append(f"{result['rehomed'] + result['orphans']} block(s) come after forever or stop in the same script, where they can never run. "
                   "Move them to where they should run: before the loop, inside it, or into a script of their own started by a broadcast.")
    if any(t.startswith("pen_") and t not in ("pen_penUp", "pen_clear", "pen_stamp") for t in types) and "pen_penDown" not in types:
        out.append("The pen is never put down, so nothing is drawn. Put pen down before the sprite moves to draw.")
    for k, name in sent.items():
        if k not in heard:
            out.append(f"broadcast [{name} v] is sent, but no script starts with when I receive [{name} v].")
    for k, name in heard.items():
        if k not in sent:
            out.append(f"when I receive [{name} v] never runs: nothing broadcasts {name}.")
    return _uniq(out)
