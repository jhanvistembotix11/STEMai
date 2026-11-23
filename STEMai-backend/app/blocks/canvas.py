"""The program on the canvas as Scratch saves it (sb3 blocks), in Scratch's words: what the builder
reads to change a program that is already there. The same labels and aliases the compiler reads
give every block its words, so a program read here compiles back to the same blocks.

Ported from GenZie (worker/core/canvas.js); keep the two in step.
"""
from __future__ import annotations

import re

from app.blocks.blocktext import BOOL, SHOWN, wording

HAT = re.compile(r"(event_when|control_start_as_clone)")
LOOPS = re.compile(r"control_(forever|repeat|repeat_until|if|if_else|while|for_each)")

# A sprite's scripts are cut to about this much in the prompt. ponytail: a longer sprite is shown
# cut, and a rewrite of it would lose the rest; the programs students build are far shorter.
SPRITE_CHARS = 6000


def _esc(s) -> str:
    return re.sub(r"([\]\\])", r"\\\1", str(s))


def target_text(t: dict, catalog: dict, problems: list) -> list[str]:
    """One target's scripts in Scratch's words. `problems` collects blocks that have no wording."""
    blocks = t.get("blocks") or {}

    def prim(v):
        # [4..8, n] numbers, [9, colour], [10, text], [11, msg, id], [12, var, id], [13, list, id]
        if v[0] in (12, 13):
            return f"({v[1]})"
        if v[0] == 11:
            return f"[{_esc(v[1])} v]"
        if v[0] in (10, 9):
            return f"[{_esc(v[1])}]"
        return f"({v[1]})"

    def input_(inp, kind):
        """What sits in an input: a reporter over a shadow wins; a menu shadow shows its choice."""
        empty = "<>" if kind == "bool" else "()"
        if not inp:
            return empty
        top = inp[1] if len(inp) > 1 else None
        v = prim(top) if isinstance(top, list) else block(top, True) if top and top in blocks else None
        if v is None and len(inp) > 2 and inp[2]:
            v = prim(inp[2]) if isinstance(inp[2], list) else block(inp[2], True)
        return empty if v is None else v

    def block(id_, in_slot):
        b = blocks.get(id_)
        if not b:
            return "()"
        if b.get("shadow"):                              # a dropdown: its choice is its only field
            fields = b.get("fields") or {}
            f = next(iter(fields), None)
            val = fields[f][0] if f else ""
            return f"[{_esc(SHOWN.get(val) or val)} v]"
        text = wording(b["opcode"], catalog)
        if not text:
            problems.append(b["opcode"])
            return "()" if in_slot else "// " + b["opcode"]
        c = catalog.get(b["opcode"]) or {"inputs": {}, "fields": []}

        def slot(m):
            nm = m.group(1) or m.group(2)
            enc = (c.get("inputs") or {}).get(nm)
            if (b.get("fields") or {}).get(nm):
                fv = b["fields"][nm][0]
                return "[" + _esc(SHOWN.get(fv) or (str(fv).lower() if (c.get("choices") or {}).get(nm) is not None else fv)) + " v]"
            if (b.get("inputs") or {}).get(nm):
                return input_(b["inputs"][nm], "bool" if enc == "bool" else "value")
            return "<>" if enc == "bool" else "[ v]" if m.group(0)[0] == "[" else "()"

        text = re.sub(r"\(([A-Za-z0-9_]+)\)|\[([A-Za-z0-9_]+)\]", slot, text)
        if not in_slot:
            return text
        return "<" + text + ">" if BOOL.fullmatch(b["opcode"]) else "(" + text + ")"

    def stack(id_, depth, out):
        pad = "  " * depth
        while id_ and id_ in blocks:
            b = blocks[id_]
            ins = b.get("inputs") or {}
            sub = ins["SUBSTACK"][1] if ins.get("SUBSTACK") else None
            sub2 = ins["SUBSTACK2"][1] if ins.get("SUBSTACK2") else None
            out.append(pad + block(id_, False))
            if LOOPS.fullmatch(b["opcode"]):
                if isinstance(sub, str):
                    stack(sub, depth + 1, out)
                if b["opcode"] == "control_if_else":
                    out.append(pad + "else")
                    if isinstance(sub2, str):
                        stack(sub2, depth + 1, out)
                out.append(pad + "end")
            id_ = b.get("next")

    scripts = []
    for id_, b in blocks.items():
        # Only scripts that run: a stack without a hat never does, and custom blocks are not supported.
        if isinstance(b, dict) and b.get("topLevel") and not b.get("shadow") and HAT.match(b.get("opcode") or ""):
            out: list[str] = []
            stack(id_, 0, out)
            scripts.append("\n".join(out))
    return scripts


def canvas_text(targets, catalog: dict) -> str:
    """`targets` as the page sends them: [{name, isStage, blocks}]. '' when nothing on the canvas runs."""
    out = []
    for t in targets if isinstance(targets, list) else []:
        scripts = target_text({"blocks": (t or {}).get("blocks")}, catalog, [])
        if not scripts:
            continue
        text = "\n\n".join(scripts)
        if len(text) > SPRITE_CHARS:
            text = text[:text.rfind("\n", 0, SPRITE_CHARS + 1)] + "\n(the rest of this sprite is left out)"
        out.append("### " + ("Stage" if t.get("isStage") else str(t.get("name") or "Sprite1")) + "\n" + text)
    return "\n\n".join(out)
