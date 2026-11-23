"""A program -> Blockzie XML.

The model writes one block per line, indented to nest, under `### Sprite` headings: either in
Scratch's own words (`move (10) steps`, read by blocktext.py) or in the knowllm notation
(`motion_movesteps STEPS=10`). catalog.json says how every block's inputs are built, so any block
in it can be placed without a hand-written rule for it. Lines that cannot be placed come back in
`skipped` with the reason, so they can be sent to the model to fix.

Ported from GenZie (worker/core/compiler.js and readable.js); keep the two in step.
"""
from __future__ import annotations

import itertools
import json
import random
import re
import string

from app.blocks.blocktext import parse_block_text, strip_comment, variables_in

# Extensions whose opcodes start with their id (pen_penDown). knowledge/extensions.json adds the rest.
EXT_IDS = {"pen", "music", "videoSensing", "text2speech", "translate"}

PRIM_TYPE = {4: "math_number", 5: "math_positive_number", 6: "math_whole_number",
             7: "math_integer", 8: "math_angle", 9: "colour_picker", 10: "text"}
HAT_OP = re.compile(r"_when|start_as_clone|procedures_definition", re.I)

# Blocks with no bottom notch: nothing may follow them. Only used without the editor's shapes.
CAP = {"control_forever", "control_stop", "control_delete_this_clone"}

COLOURS = {
    "black": "#000000", "white": "#ffffff", "red": "#ff0000", "green": "#00cc44",
    "blue": "#0066ff", "yellow": "#ffdd00", "orange": "#ff8c1a", "purple": "#9966ff",
    "pink": "#ff66cc", "brown": "#996633", "grey": "#888888", "gray": "#888888",
}

# ── XML helpers ──────────────────────────────────────────────────────────
_ids = itertools.count(1001)


def _uid() -> str:
    return f"ai{next(_ids)}"


def _esc(s) -> str:
    return (str(s).replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;").replace('"', "&quot;"))


def _fld(name, v) -> str:
    return f'<field name="{name}">{_esc(v)}</field>'


# Variables and broadcasts need a stable id and must exist in the workspace before a block
# referencing them is placed. _seen collects them per compile.
_REF_IDS: dict[str, str] = {}
_seen: dict | None = None


def _ref_id(kind: str, name: str) -> str:
    k = f"{kind}:{name.lower()}"
    if k not in _REF_IDS:
        _REF_IDS[k] = kind[0] + "".join(random.choices(string.ascii_lowercase + string.digits, k=8))
    if _seen is not None and kind in _seen:
        _seen[kind][name.lower()] = {"name": name, "id": _REF_IDS[k]}
    return _REF_IDS[k]


def _var_field(name) -> str:
    return f'<field name="VARIABLE" id="{_ref_id("var", name)}" variabletype="">{_esc(name)}</field>'


def _var_reporter(name) -> str:
    return f'<block type="data_variable" id="{_uid()}">{_var_field(name)}</block>'


def _cast_field(name) -> str:
    return (f'<field name="BROADCAST_OPTION" id="{_ref_id("cast", name)}" '
            f'variabletype="broadcast_msg">{_esc(name)}</field>')


def _list_field(name) -> str:
    return f'<field name="LIST" id="{_ref_id("list", name)}" variabletype="list">{_esc(name)}</field>'


def _colour(v) -> str:
    s = str(v).strip().lower()
    return s if re.fullmatch(r"#[0-9a-f]{6}", s) else COLOURS.get(s, "#000000")


def _plain(v: dict):
    """The plain value of an argument: its text, number or name."""
    if "str" in v:
        return v["str"]
    if "num" in v:
        return v["num"]
    return v.get("name")


# ── Reading and checking one line ────────────────────────────────────────

def parse_call(s: str):
    """`opcode NAME=value NAME=value` -> {op, args: {NAME: {num|str|name|call}}}, or None."""
    s = s.strip()
    m = re.match(r"([A-Za-z]\w*)\s*", s)
    if not m:
        return None
    call = {"op": m.group(1), "args": {}}
    i = m.end()
    while i < len(s):
        km = re.match(r"([A-Za-z_]\w*)=", s[i:])
        if km:
            name = km.group(1)
            i += km.end()
        elif not call["args"]:
            # `(sensing_distanceto _mouse_)`: one value without its name; check_call gives it the only slot.
            name = "?"
        else:
            return None
        if i < len(s) and s[i] == '"':
            end = i + 1
            while end < len(s) and not (s[end] == '"' and s[end - 1] != "\\"):
                end += 1
            try:
                v = {"str": json.loads(s[i:end + 1])}
            except ValueError:
                v = {"str": s[i + 1:end]}
            i = end + 1
        elif i < len(s) and s[i] == "[":
            end = s.find("]", i)
            if end < 0:
                return None
            v = {"name": s[i + 1:end]}
            i = end + 1
        elif i < len(s) and s[i] == "(":
            depth, in_str, end = 0, False, i
            while end < len(s):
                c = s[end]
                if in_str:
                    if c == '"' and s[end - 1] != "\\":
                        in_str = False
                elif c == '"':
                    in_str = True
                elif c == "(":
                    depth += 1
                elif c == ")":
                    depth -= 1
                    if depth == 0:
                        break
                end += 1
            if depth != 0:
                return None
            text = s[i + 1:end].strip()
            inner = parse_call(text)
            # `Y=(160)` or `MESSAGE=("hi")`: a plain value in round brackets.
            if re.fullmatch(r"-?\d+(\.\d+)?", text):
                v = {"num": text}
            elif re.fullmatch(r'"(?:[^"\\]|\\.)*"', text):
                v = {"str": text[1:-1]}
            elif inner:
                v = {"call": inner}
            else:
                return None
            i = end + 1
        else:
            ws = re.search(r"\s|$", s[i:])
            v = {"num": s[i:i + ws.start()]}
            i += ws.start()
        call["args"][name] = v
        while i < len(s) and s[i] in " \t":
            i += 1
    if "?" in call["args"] and len(call["args"]) > 1:
        return None
    return call


def slot_names(c: dict) -> list[str]:
    """A block's input and field names; a dropdown known only from the editor's choices is a field too."""
    names = [n for n, enc in c.get("inputs", {}).items() if enc != "stack"] + list(c.get("fields", []))
    for n in (c.get("choices") or {}):
        if n not in names:
            names.append(n)
    return names


CORE = re.compile(r"(motion|looks|sound|event|control|sensing|operator|data|pen)")
_alias_cache: dict[int, tuple] = {}


def _norm(s: str) -> str:
    return s.lower().replace("_", "")


def _aliases(catalog: dict) -> dict:
    """ops: misspellings; prefixes: the categories opcodes start with; tails: core blocks by bare name."""
    hit = _alias_cache.get(id(catalog))
    if hit and hit[0] is catalog:
        return hit[1]
    a = {"ops": {}, "prefixes": set(), "tails": {}}

    def put(m, k, o):
        m[k] = "" if (m.get(k) and m[k] != o) else o

    for o in catalog:
        p = o.split("_")[0]
        tail = o[len(p) + 1:]
        a["prefixes"].add(p)
        put(a["ops"], _norm(o), o)
        put(a["ops"], _norm(p + re.sub("^" + re.escape(p), "", tail, count=1, flags=re.I)), o)
        if CORE.fullmatch(p):
            put(a["tails"], _norm(tail), o)
    if len(_alias_cache) > 16:
        _alias_cache.clear()
    _alias_cache[id(catalog)] = (catalog, a)
    return a


def real_op(op: str, catalog: dict):
    """The catalog opcode a misspelt one means (`pen_up` is pen_penUp), or None."""
    if op in catalog:
        return op
    return _aliases(catalog)["ops"].get(_norm(op)) or None


def clean_line(t: str) -> str:
    """Slips outside quoted text: `NAME:value` or `NAME[x]` for NAME=, and a trailing `; comment`."""
    parts = re.split(r'("(?:[^"\\]|\\.)*")', t)
    out = ""
    for i, p in enumerate(parts):
        if i % 2:
            out += p
            continue
        m = re.search(r";|//", p)
        if m:
            p = p[:m.start()]
        out += re.sub(r"\b([A-Z][A-Z0-9_]*)(?:\s*:\s*|(?=[\[(\"]))", r"\1=", p)
        if m:
            break
    return out.strip()


def is_notation(line) -> bool:
    """A line in the notation starts with an opcode; anything else is read as Scratch's own words."""
    return bool(re.match(r"[A-Za-z][A-Za-z0-9]*_\w*(\s|$)", str(line).strip(), re.A))


def read_line(line, catalog: dict, vars_=None) -> dict:
    """One program line in either form: {call}, or {why} it cannot be read. `vars_` is
    variables_in(program), which tells a variable from text in Scratch's words."""
    t = str(line).strip()
    if not is_notation(t):
        return parse_block_text(t, catalog, vars_)
    call = parse_call(clean_line(t))
    return {"call": call} if call else {"why": "not written as opcode NAME=value"}


def pick_choice(options, v):
    """The listed choice a value means, ignoring case ("high" -> "HIGH"), or None."""
    v = str(v).lower()
    for o in options:
        if str(o).lower() == v:
            return o
    return None


def check_call(call: dict, catalog: dict, shape, in_slot: bool):
    """Why a call cannot be placed, or None if it can."""
    call["op"] = real_op(call["op"], catalog) or call["op"]
    c = catalog.get(call["op"])
    if not c or c.get("shadow_only"):
        return "not a block in this editor"
    s = shape(call["op"]) if shape else None
    if s and in_slot and not s.get("out"):
        return f'{call["op"]} is a stack block, it cannot go inside a slot'
    if s and not in_slot and s.get("out"):
        return f'{call["op"]} is a reporter, it must go inside another block'
    slots = slot_names(c)
    given = list(call["args"])
    # One value under a name the block does not have: a block with one slot can only mean that slot.
    if len(given) == 1 and given[0] not in slots:
        if len(slots) == 1:
            call["args"][slots[0]] = call["args"].pop(given[0])
        elif given[0] == "?":
            return (f'{call["op"]} needs its values written as NAME=value, with the names {", ".join(slots)}'
                    if slots else f'{call["op"]} takes no values')
    for n in list(call["args"]):
        if n not in slots:
            return f'{call["op"]} has no {n}' + (f' (its names: {", ".join(slots)})' if slots else "")
        a = call["args"][n]
        ch = (c.get("choices") or {}).get(n)
        # A bare name in round brackets: `(answer)` is sensing_answer; `(ballX)` is a variable.
        if "call" in a and not a["call"]["args"] and not real_op(a["call"]["op"], catalog):
            al = _aliases(catalog)
            reporter = al["tails"].get(_norm(a["call"]["op"]))
            if reporter and not slot_names(catalog[reporter]):
                a["call"]["op"] = reporter
            elif not ("_" in a["call"]["op"][1:] and a["call"]["op"].split("_")[0] in al["prefixes"]):
                a = call["args"][n] = {"name": a["call"]["op"]}
        plain = a["str"] if "str" in a else a.get("num")
        if ch and plain is not None and pick_choice(ch, plain) is None:
            return f'{call["op"]} {n} must be one of: {", ".join(map(str, ch[:12]))}'
        if "call" in a:
            why = check_call(a["call"], catalog, shape, True)
            if why:
                return why
    return None


def _shadow_xml(enc, name, plain) -> str:
    """The shadow block under a slot, holding `plain` when the slot has a plain value."""
    plain = "" if plain is None else str(plain)
    if isinstance(enc, dict) and enc.get("menu"):
        return f'<shadow type="{enc["menu"]}" id="{_uid()}">{_fld(enc.get("field") or name, plain)}</shadow>'
    p = enc.get("prim") if isinstance(enc, dict) else None
    if p == 11:
        return f'<shadow type="event_broadcast_menu" id="{_uid()}">{_cast_field(plain or "message1")}</shadow>'
    if p not in PRIM_TYPE:
        return ""  # a condition slot has no shadow
    field = "COLOUR" if p == 9 else "TEXT" if p == 10 else "NUM"
    return f'<shadow type="{PRIM_TYPE[p]}" id="{_uid()}">{_fld(field, _colour(plain) if p == 9 else plain)}</shadow>'


# ── A whole program ──────────────────────────────────────────────────────

def compile_know(text: str, catalog: dict, shape=None, default_hat: str | None = None) -> dict:
    """Notation -> one list of XML stacks per sprite heading.

    `default_hat` is the last resort: a script still without a hat after the repair round gets one.
    """
    global _seen
    _seen = {"var": {}, "cast": {}, "list": {}, "ext": {}}

    def is_hat(op):
        s = shape(op) if shape else None
        return (not s.get("prev") and not s.get("out")) if s else bool(HAT_OP.search(op))

    def is_cap(op):
        s = shape(op) if shape else None
        return (not s.get("next")) if s else op in CAP

    def stops_here(call) -> bool:
        """`stop [other scripts in sprite]` lets the script go on below it; the other stops end it."""
        if call["op"] != "control_stop":
            return is_cap(call["op"])
        v = call["args"].get("STOP_OPTION")
        return not re.match(r"other scripts", str(_plain(v) if v else "all"), re.I)

    body = re.sub(r"```[a-z]*", "", str(text), flags=re.I)
    missing = re.search(r"^\s*MISSING\b:?\s*(.*)$", body, re.M)
    vars_ = variables_in(body)

    # One section per ### sprite heading; lines before any heading go to the open sprite.
    sections = [{"name": None, "lines": []}]
    by_name: dict[str, dict] = {}
    cur = sections[0]
    for line in body.split("\n"):
        h = re.match(r"^\s*#{2,}\s*(.+?)\s*$", line)
        if h:
            # Models annotate headings: "### Cell (win check logic)" is still the sprite Cell.
            nm = re.sub(r"\s*(:|\s[-–—])\s.*$", "", re.sub(r"\s*\(.*\)$", "", h.group(1))) or h.group(1)
            cur = by_name.setdefault(nm.lower(), {"name": nm, "lines": []})
            if cur not in sections:
                sections.append(cur)
            continue
        if not line.strip() or re.match(r"^\s*(#|//|;)", line) or re.match(r"^\s*MISSING\b", line):
            continue
        cur["lines"].append(line)

    counts = {"made": 0, "adopted": 0, "orphans": 0, "rehomed": 0}
    skipped: list[str] = []
    headless: list[str] = []
    calls: list[dict] = []

    def tree(lines):
        nodes: list = []
        stack = [{"indent": -1, "children": nodes}]
        for line in lines:
            indent = len(re.match(r"^\s*", line).group(0).replace("\t", "    "))
            t = clean_line(line)
            if re.fullmatch(r"else\s*:?", t, re.I):
                while len(stack) > 1 and stack[-1]["indent"] > indent:
                    stack.pop()
                top = stack[-1]
                node = top.get("node")
                if node and not top.get("second") and re.fullmatch(r"control_if(_else)?", node["call"]["op"]):
                    node["call"]["op"] = "control_if_else"
                    stack[-1] = {"indent": top["indent"], "children": node["children2"], "node": node, "second": True}
                else:
                    skipped.append("else (no if before it)")
                continue
            if re.fullmatch(r"(end|end ?(if|repeat|forever|loop)|\})", t, re.I):
                if len(stack) > 1:
                    stack.pop()
                continue
            read = read_line(line, catalog, vars_)
            call = read.get("call")
            why = check_call(call, catalog, shape, False) if call else read["why"]
            if why:
                skipped.append(f"{(t if is_notation(line) else line.strip())[:70]} — {why}")
                continue
            # A hat has no top connector, so it always starts a script at the top level.
            if is_hat(call["op"]):
                del stack[1:]
            while len(stack) > 1 and indent <= stack[-1]["indent"]:
                top = stack[-1]
                # An empty loop or if followed by a line at its own level: the body was not indented.
                if indent == top["indent"] and top.get("node") and not top["children"]:
                    top["indent"] = indent - 1
                    counts["adopted"] += 1
                    break
                stack.pop()
            node = {"call": call, "children": [], "children2": []}
            stack[-1]["children"].append(node)
            counts["made"] += 1
            calls.append(call)
            if catalog[call["op"]].get("inputs", {}).get("SUBSTACK"):
                stack.append({"indent": indent, "children": node["children"], "node": node})
        return nodes

    def block_inner(call, node) -> str:
        c = catalog[call["op"]]
        inner = ""
        # Blockly gives control_stop a bottom connector only when its mutation says so.
        if call["op"] == "control_stop":
            inner += f'<mutation hasnext="{"false" if stops_here(call) else "true"}"></mutation>'
        prefix = call["op"].split("_")[0]
        if prefix in EXT_IDS:
            _seen["ext"][prefix] = {"name": prefix, "id": prefix}
        for n, v in call["args"].items():
            plain = _plain(v)
            ch = (c.get("choices") or {}).get(n)
            if ch and v.get("name") is None and plain is not None:
                plain = pick_choice(ch, plain) or plain
            inputs = c.get("inputs", {})
            if n not in inputs:  # a field
                inner += (_var_field(plain) if n == "VARIABLE"
                          else _list_field(plain) if n == "LIST"
                          else _cast_field(plain) if n == "BROADCAST_OPTION"
                          else _fld(n, "" if plain is None else plain))
                continue
            enc = inputs[n]
            if enc == "stack":
                continue
            takes_name = isinstance(enc, dict) and (enc.get("menu") or enc.get("prim") == 11)
            if "call" in v:
                as_block = f'<block type="{v["call"]["op"]}" id="{_uid()}">{block_inner(v["call"], None)}</block>'
            elif v.get("name") is not None and not takes_name:
                as_block = _var_reporter(v["name"])
            else:
                as_block = ""
            inner += f'<value name="{n}">{_shadow_xml(enc, n, "" if as_block else plain)}{as_block}</value>'
        if node:
            a, b = chain(node["children"]), chain(node["children2"])
            if a:
                inner += f'<statement name="SUBSTACK">{a}</statement>'
            if b:
                inner += f'<statement name="SUBSTACK2">{b}</statement>'
        return inner

    def chain(nodes) -> str:
        # Up to the first cap: nothing attaches below a cap.
        cut = next((i for i, n in enumerate(nodes) if stops_here(n["call"])), len(nodes) - 1)
        counts["orphans"] += max(0, len(nodes) - 1 - cut)
        parts = [(n["call"]["op"], block_inner(n["call"], n)) for n in nodes[:cut + 1]]
        xml = ""
        for op, inner in reversed(parts):
            xml = f'<block type="{op}" id="{_uid()}">{inner}' + (f"<next>{xml}</next>" if xml else "") + "</block>"
        return xml

    # Scripts start at hats; blocks after a cap get the script's own hat so they still run.
    def runs_of(nodes):
        scripts, cur_list = [], None
        for n in nodes:
            if is_hat(n["call"]["op"]) or cur_list is None:
                cur_list = []
                scripts.append(cur_list)
            cur_list.append(n)
        runs = []
        for lst in scripts:
            if not is_hat(lst[0]["call"]["op"]):  # a stack without a hat never runs
                headless.append(lst[0]["call"]["op"])
                if default_hat and default_hat in catalog:
                    lst.insert(0, {"call": {"op": default_hat, "args": {}}, "children": [], "children2": []})
            parts = [[]]
            for n in lst:
                parts[-1].append(n)
                if stops_here(n["call"]):
                    parts.append([])
            for i, part in enumerate(parts):
                if not part:
                    continue
                if i > 0 and not is_hat(part[0]["call"]["op"]):
                    counts["rehomed"] += len(part)
                    head = lst[0]["call"]
                    part.insert(0, {"call": head if is_hat(head["op"]) else {"op": "event_whenflagclicked", "args": {}},
                                    "children": [], "children2": []})
                runs.append(part)
        return runs

    sprites = []
    for s in sections:
        start = len(calls)
        runs = runs_of(tree(s["lines"]))
        stacks = [chain(r) for r in runs]
        if stacks:
            sprites.append({"name": s["name"], "stacks": stacks,
                            "scripts": [[n["call"]["op"] for n in r] for r in runs],
                            "calls": calls[start:]})        # this sprite's lines, for checks per sprite

    result = {
        "sprites": sprites,
        "stacks": [x for s in sprites for x in s["stacks"]],
        "scripts": [x for s in sprites for x in s["scripts"]],
        "orphans": counts["orphans"], "rehomed": counts["rehomed"], "adopted": counts["adopted"],
        "skipped": skipped, "count": counts["made"], "headless": headless,
        "calls": calls,          # every line placed, as read: for checks that need structure, not text
        "missing": (missing.group(1).strip() or "a block that is not available") if missing else None,
        "vars": list(_seen["var"].values()), "casts": list(_seen["cast"].values()),
        "lists": list(_seen["list"].values()), "exts": list(_seen["ext"]),
    }
    _seen = None
    return result


# ── The program in palette words (what a student reads and builds by hand) ──

# Blocks whose palette text is an icon or differs from their name.
PALETTE_WORDS = {"event_whenflagclicked": "when green flag clicked", "pen_clear": "erase all"}

def _value_text(v, catalog) -> str:
    if "call" in v:
        return "(" + call_text(v["call"], catalog) + ")"
    return str(_plain(v))


def call_text(call: dict, catalog: dict) -> str:
    """Palette text with the values put in: `(NAME)`/`[NAME]` slots by name, `%1` slots in order."""
    op = real_op(call["op"], catalog)
    if op in PALETTE_WORDS:
        return PALETTE_WORDS[op]
    c = catalog.get(op) if op else None
    # Without palette text (an extension not loaded yet), "pen_penDown" reads "pen down".
    label = (c or {}).get("label") or re.sub(r"([a-z])([A-Z])", r"\1 \2", re.sub(
        r"_", " ", re.sub(r"^[a-z0-9]+_", "", op or call["op"], flags=re.I))).lower()
    used = set()

    def by_name(m):
        n = m.group(1)
        if n not in call["args"]:
            return m.group(0)
        used.add(n)
        return _value_text(call["args"][n], catalog)

    text = re.sub(r"[(\[]([A-Za-z0-9_]+)[)\]]", by_name, label)
    rest = iter([n for n in call["args"] if n not in used])

    def in_order(_m):
        n = next(rest, None)
        return _value_text(call["args"][n], catalog) if n is not None else ""

    text = re.sub(r"%\d+", in_order, text)
    return re.sub(r"\s+", " ", text).strip()


def readable_program(program: str, catalog: dict) -> str:
    """Each block line in palette words, indented like the blocks; sprite headings kept."""
    out = []
    for line in str(program).split("\n"):
        t = line.strip()
        if not t:
            continue
        head = re.match(r"^#{2,}\s*(.+)$", t)
        if head:
            out.append("\n" + head.group(1))
            continue
        lead = re.match(r"^\s*", line).group(0)
        if re.fullmatch(r"else\s*:?", t, re.I):
            out.append(lead + "else")
            continue
        if re.fullmatch(r"end", t, re.I):
            continue
        # A line already in Scratch's words is shown as written; the notation is put into them.
        call = read_line(t, catalog).get("call")
        if call:
            out.append(lead + (call_text(call, catalog) if is_notation(t) else strip_comment(t)))
    return "\n".join(out).strip("\n")
