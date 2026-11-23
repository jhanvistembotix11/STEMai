"""Scratch's own block words -> the compiler's call shape.

Models have read a great deal of Scratch written as text (the "scratchblocks" form of the Scratch
forums and wiki): `move (10) steps`, `if <touching [edge v]?> then`, `end`. This reads one such line
against the editor's block labels ("move (STEPS) steps") and returns the same call the notation
gives (`motion_movesteps STEPS=10`), so the compiler places both alike. Labels the editor shows as
icons, or does not report until an extension loads, come from ALIASES.

  (10)  (score)  ((a) + (b))   round: a number, a variable, or a reporter block
  [Hello]                      square: text
  [score v]  (e v)             a dropdown choice, or the variable, list or message it names
  <mouse down?>                angle: a condition

Ported from GenZie (worker/core/blocktext.js); keep the two in step. test_blocks.py compares both
on the same lines (test_data/blocks_parity.json).
"""
from __future__ import annotations

import re

# Wordings the editor's labels do not give. `only` replaces the label: Blockzie draws the turn arrows
# as icons, so both turn blocks read "turn (DEGREES) degrees".
ALIASES = {
    "event_whenflagclicked": ["when green flag clicked", "when flag clicked", "when @greenFlag clicked", "when ⚑ clicked"],
    "motion_turnright": {"only": ["turn right (DEGREES) degrees", "turn cw (DEGREES) degrees", "turn ↻ (DEGREES) degrees",
                                  "turn @turnRight (DEGREES) degrees", "turn (DEGREES) degrees", "turn right (DEGREES)"]},
    "motion_turnleft": {"only": ["turn left (DEGREES) degrees", "turn ccw (DEGREES) degrees", "turn ↺ (DEGREES) degrees",
                                 "turn @turnLeft (DEGREES) degrees", "turn left (DEGREES)"]},
    # Written as `if <> then`, `else`, `end`: the compiler turns the if into an if-else at the `else`.
    "control_if_else": {"only": []},
    "control_if": ["if (CONDITION)"],
    "control_delete_this_clone": ["delete this clone"],
    "control_wait": ["wait (DURATION) secs", "wait (DURATION) second"],
    "sound_play": ["play sound (SOUND_MENU)"],               # Scratch 2's name for "start sound"
    "sensing_coloristouchingcolor": ["(COLOR) is touching (COLOR2) ?"],
    "looks_sayforsecs": ["say (MESSAGE) for (SECS) secs"],
    "looks_thinkforsecs": ["think (MESSAGE) for (SECS) secs"],
    "motion_glidesecstoxy": ["glide (SECS) seconds to x: (X) y: (Y)"],
    "motion_glideto": ["glide (SECS) seconds to (TO)"],
    "pen_clear": ["erase all", "clear"],
    "pen_stamp": ["stamp"],
    "pen_penDown": ["pen down"],
    "pen_penUp": ["pen up"],
    "pen_setPenColorToColor": ["set pen color to (COLOR)"],
    "pen_setPenSizeTo": ["set pen size to (SIZE)"],
    "pen_changePenSizeBy": ["change pen size by (SIZE)"],
    "pen_setPenColorParamTo": ["set pen (COLOR_PARAM) to (VALUE)"],
    "pen_changePenColorParamBy": ["change pen (COLOR_PARAM) by (VALUE)"],
}

# The pen blocks the knowledge base lacks (no company project uses them), as the pen extension
# describes them once it loads. Added to the catalog only where the editor has not reported them.
PEN_BLOCKS = {
    "pen_changePenSizeBy": {"inputs": {"SIZE": {"prim": 4}}, "fields": []},
    "pen_setPenColorParamTo": {"inputs": {"COLOR_PARAM": {"menu": "pen_menu_colorParam", "field": "colorParam"}, "VALUE": {"prim": 4}},
                               "fields": [], "choices": {"COLOR_PARAM": ["color", "saturation", "brightness", "transparency"]}},
    "pen_changePenColorParamBy": {"inputs": {"COLOR_PARAM": {"menu": "pen_menu_colorParam", "field": "colorParam"}, "VALUE": {"prim": 4}},
                                  "fields": [], "choices": {"COLOR_PARAM": ["color", "saturation", "brightness", "transparency"]}},
}

# Dropdown words for the editor's special menu values.
SPECIAL = {"random position": "_random_", "random": "_random_", "mouse-pointer": "_mouse_", "mouse pointer": "_mouse_",
           "mouse": "_mouse_", "edge": "_edge_", "myself": "_myself_", "stage": "_stage_"}
NAMED = {"VARIABLE", "LIST", "BROADCAST_OPTION"}
NUM = re.compile(r"-?(\d+\.?\d*|\.\d+)(e-?\d+)?", re.I | re.A)


def _num(s) -> bool:
    return bool(NUM.fullmatch(str(s)))


def _has(v: dict, k: str) -> bool:
    """JS `v.k != null`."""
    return v.get(k) is not None


def _choice(lst, v):
    v = re.sub(r"^colour$", "color", str(v).lower())   # British spelling of Scratch's "color"
    for x in lst:
        if str(x).lower() == v:
            return x
    return None


def _word(w) -> str:
    """A word as it is compared: case, and the punctuation labels and models disagree on, do not count."""
    return re.sub(r"^colour$", "color", re.sub(r"^[,?%]+|[:?,%]+$", "", str(w).lower()))


# ── Reading a line into words and bracket groups ────────────────────────

def _is_op(s: str, i: int) -> bool:
    """`<` and `>` with a space on both sides compare numbers; anywhere else they bracket a condition."""
    return 0 < i < len(s) - 1 and s[i - 1] == " " and s[i + 1] == " "


def _close_of(s: str, i: int) -> int:
    """The index of the bracket that closes the one at `i`, or -1."""
    want = []
    j = i
    while j < len(s):
        c = s[j]
        if c == "\\":
            j += 2
            continue
        if c == "[":                                   # text: nothing nests inside it
            k = j + 1
            while k < len(s) and not (s[k] == "]" and s[k - 1] != "\\"):
                k += 1
            if k >= len(s):
                return -1
            if not want:
                return k
            j = k + 1
            continue
        if c == "(":
            want.append(")")
        elif c == "<" and not _is_op(s, j):
            want.append(">")
        elif (c == ")" or (c == ">" and not _is_op(s, j))) and want:
            if want[-1] != c:
                return -1
            want.pop()
            if not want:
                return j
        j += 1
    return -1


def lex(s: str):
    """Tokens: {k: 'word' | 'round' | 'bool' | 'text' | 'menu', v}. None when a bracket is not closed."""
    out, i = [], 0
    while i < len(s):
        c = s[i]
        if c in " \t":
            i += 1
            continue
        if c in "([" or (c == "<" and not _is_op(s, i)):
            end = _close_of(s, i)
            if end < 0:
                return None
            raw = s[i + 1:end]
            inner = raw.strip()
            m = re.fullmatch(r"(.*?)\s+v", inner)
            m = m.group(1) if m else ("" if inner == "v" else None)
            if c == "[":
                out.append({"k": "menu", "v": m} if m is not None else {"k": "text", "v": re.sub(r"\\(.)", r"\1", raw)})
            elif c == "(":
                # `(e v)`: a dropdown written round, as some Scratch text does.
                out.append({"k": "menu", "v": m} if m is not None and not re.search(r"[(\[<]", inner)
                           else {"k": "round", "v": inner})
            else:
                out.append({"k": "bool", "v": inner})
            i = end + 1
            continue
        j = i
        while j < len(s) and not re.match(r"[\s(\[]", s[j]) and not (s[j] == "<" and not _is_op(s, j)):
            j += 1
        if j == i:          # a lone whitespace character the loop above does not skip (JS would spin here)
            i += 1
            continue
        w = s[i:j]
        xy = re.fullmatch(r"([a-z]+):(-?[\d.]+)", w, re.I)
        # `x:0` written without a space or brackets: the word and the number.
        if xy:
            out += [{"k": "word", "v": xy.group(1) + ":"}, {"k": "word", "v": xy.group(2)}]
        elif _word(w):
            out.append({"k": "word", "v": w})
        i = j
    return out


# ── The editor's labels as patterns ─────────────────────────────────────

def _slot_kind(c: dict, name: str):
    enc = (c.get("inputs") or {}).get(name)
    if enc == "stack":
        return None
    if enc == "bool":
        return "bool"
    if isinstance(enc, dict) and enc.get("menu"):
        return "menu"
    if isinstance(enc, dict) and enc.get("prim") == 11:
        return "name"
    if enc:
        return "value"
    if name in NAMED:
        return "name"
    if name in (c.get("fields") or []) or (c.get("choices") or {}).get(name) is not None:
        return "field"
    return None


def _pattern(label: str, c: dict):
    """"say (MESSAGE) for (SECS) seconds" -> [{w: 'say'}, {slot: 'MESSAGE', kind: 'value'}, ...], or
    None when the label names a slot the block does not have."""
    out = []
    # `%1` labels (the knowledge base's) name no slot: only a block with one slot can be read from them.
    only = []
    for n in [n for n, e in (c.get("inputs") or {}).items() if e != "stack"] + list(c.get("fields") or []) + list(c.get("choices") or {}):
        if n not in only:
            only.append(n)
    for m in re.finditer(r"\(([A-Za-z0-9_]+)\)|\[([A-Za-z0-9_]+)\]|(%\d+)|(\S+)", label):
        if m.group(3) and len(only) != 1:
            return None
        name = m.group(1) or m.group(2) or (only[0] if m.group(3) else None)
        if name:
            kind = _slot_kind(c, name)
            if not kind:
                return None
            out.append({"slot": name, "kind": kind})
        elif _word(m.group(4)):
            out.append({"w": _word(m.group(4))})
    return out or None


_pattern_cache: dict[int, tuple] = {}


def _patterns_of(catalog: dict) -> list:
    hit = _pattern_cache.get(id(catalog))
    if hit and hit[0] is catalog:
        return hit[1]
    p = []
    for op, c in catalog.items():
        a = ALIASES.get(op)
        if not c or c.get("shadow_only"):
            continue
        labels = a["only"] if isinstance(a, dict) else [c.get("label")] + (a or [])
        for lab in labels:
            pat = _pattern(lab, c) if lab else None
            words = sum(1 for t in pat if "w" in t) if pat else 0
            # A label that is only a slot ("[VALUE]") has nothing to recognise it by: it would take any bracket.
            if pat and words:
                p.append({"op": op, "pat": pat, "words": words})
    if len(_pattern_cache) > 16:
        _pattern_cache.clear()
    _pattern_cache[id(catalog)] = (catalog, p)
    return p


# ── Filling a slot ──────────────────────────────────────────────────────

def _fill(s: dict, t: dict, c: dict, ctx: dict):
    """{v, score} when token `t` can fill slot `s` of block `c`, else {why} or None."""
    ch = (c.get("choices") or {}).get(s["slot"])
    k, tv = t["k"], t["v"]
    if s["kind"] == "bool":
        if k not in ("bool", "round"):
            return None
        if not tv:
            return {"score": 2}                        # an empty condition: left empty
        r = _read(tv, ctx, True)
        return {"v": {"call": r["call"]}, "score": 3 if k == "bool" else 1} if r.get("call") else r
    if s["kind"] == "name":
        if k in ("menu", "text"):
            return {"v": {"name": tv}, "score": 3 if k == "menu" else 2}
        if k == "round" and tv and not re.search(r"[(\[<]", tv):
            return {"v": {"name": tv}, "score": 1}
        return None
    if s["kind"] == "field":
        if k not in ("menu", "text", "word") and not (k == "round" and tv and not re.search(r"[(\[<]", tv)):
            return None
        if ch:
            # An empty dropdown (`[ v]`) gets the menu's first choice, as Blockzie shows it, instead of losing the line.
            pick = ch[0] if k == "menu" and not tv.strip() else _choice(ch, tv)
            if pick is None:
                return {"why": s["slot"] + " must be one of: " + ", ".join(map(str, ch[:12]))}
            return {"v": {"str": pick}, "score": 3 if k == "menu" else 1}
        return {"v": {"str": tv}, "score": 3 if k == "menu" else 0 if k == "word" else 2}
    if s["kind"] == "menu":
        if k in ("menu", "text"):
            v = SPECIAL.get(tv.lower()) or tv
            if ch:
                p2 = ch[0] if k == "menu" and not v.strip() else _choice(ch, v)
                if p2 is None:
                    return {"why": s["slot"] + " must be one of: " + ", ".join(map(str, ch[:12]))}
                v = p2
            return {"v": {"str": v}, "score": 3 if k == "menu" else 2}
        if k in ("round", "bool"):
            r2 = _read(tv, ctx, True)
            return {"v": {"call": r2["call"]}, "score": 1} if r2.get("call") else None
        # `set digital pin 10 out low`: a dropdown's choice written bare. Only an exact listed choice.
        if k == "word" and ch:
            p3 = _choice(ch, tv)
            return None if p3 is None else {"v": {"str": p3}, "score": 1}
        return None
    # A value slot: a number, text, a variable, or a reporter.
    if k == "word":
        return {"v": {"num": tv}, "score": 1} if _num(tv) else None
    if k == "text":
        return {"v": {"str": tv}, "score": 3}
    if k == "menu":
        return {"v": {"num": tv} if _num(tv) else {"str": tv}, "score": 1}
    x = tv
    if k == "round":
        if x == "" or _num(x):
            return {"v": {"num": x}, "score": 3}
        if re.fullmatch(r'"(?:[^"\\]|\\.)*"', x):
            return {"v": {"str": x[1:-1]}, "score": 2}
    # `([speed v])`: a variable's dropdown in round brackets, the way some write a variable.
    one = lex(x) if k == "round" else None
    if one and len(one) == 1 and one[0]["k"] == "menu":
        return {"v": {"name": one[0]["v"]}, "score": 1}
    r3 = _read(x, ctx, True)
    if r3.get("call"):
        return {"v": {"call": r3["call"]}, "score": 3}
    if k == "round" and not re.search(r"[(\[<]", x):
        # A plain name is a variable, as in Scratch's own text. Only in a text slot, and only when no line
        # sets it, is a sentence (punctuation, or more than three words) taken as the text it reads as.
        enc = (c.get("inputs") or {}).get(s["slot"])
        text = (isinstance(enc, dict) and enc.get("prim") == 10 and not (ctx["vars"] and ctx["vars"].get(x.lower()))
                and (bool(re.search(r"[?!.,:;'\"]", x)) or len(re.split(r"\s+", x)) > 3))
        return {"v": {"str": x} if text else {"name": x}, "score": 2}
    return r3 if r3.get("why") else None


# ── A whole line ────────────────────────────────────────────────────────

def _read(text: str, ctx: dict, in_slot: bool) -> dict:
    toks = lex(text)
    if toks is None:
        return {"why": "a bracket is not closed"}
    if not toks:
        return {"why": "empty"}
    # A line that is only a bracket: `(x position)` or `<mouse down?>` written on its own.
    if not in_slot and len(toks) == 1 and toks[0]["k"] in ("round", "bool"):
        return _read(toks[0]["v"], ctx, True)
    key = ("1" if in_slot else "0") + text
    if key in ctx["memo"]:
        return ctx["memo"][key]
    best, why, math = None, None, ctx["catalog"].get("operator_mathop")
    # `floor (x)`, `sqrt (x)`: how most languages write it, for Scratch's `([floor v] of (x))`.
    fn = (len(toks) == 2 and toks[0]["k"] == "word" and math and math.get("choices")
          and _choice((math["choices"].get("OPERATOR") or []), toks[0]["v"]))
    if fn and toks[1]["k"] == "round":
        n = _fill({"slot": "NUM", "kind": "value"}, toks[1], math, ctx)
        if n and n.get("v"):
            ctx["memo"][key] = {"score": 0, "call": {"op": "operator_mathop", "args": {"OPERATOR": {"str": fn}, "NUM": n["v"]}}}
            return ctx["memo"][key]
    for p in _patterns_of(ctx["catalog"]):
        pat = p["pat"]
        if len(pat) != len(toks):
            continue
        c = ctx["catalog"][p["op"]]
        # The words first: they rule out almost every block before any bracket is read.
        if any(("w" in s and (t["k"] != "word" or _word(t["v"]) != s["w"]))
               or ("w" not in s and t["k"] == "word" and not _num(t["v"]) and s["kind"] not in ("field", "menu"))
               for s, t in zip(pat, toks)):
            continue
        score, args, ok = 0, {}, True
        for s, t in zip(pat, toks):
            if "w" in s:
                score += 10
                continue
            f = _fill(s, t, c, ctx)
            if not f:
                ok = False
                break
            # A dropdown that holds no listed choice names its block; a slot that holds no block names itself.
            if f.get("why"):
                why = why or (f["why"] if f["why"][0] == '"' else p["op"] + " " + f["why"])
                ok = False
                break
            if f.get("v"):
                args[s["slot"]] = f["v"]
            score += f["score"]
        if ok and (best is None or score > best["score"]):
            best = {"score": score, "call": {"op": p["op"], "args": args}}
    if best is None:
        best = ({"why": why} if why
                else {"why": "custom blocks (define) are not supported yet"} if re.match(r"define\b", text, re.I)
                else {"why": (f'"{text}" is ' if in_slot else "") + "not a block in this editor" + _near(toks, ctx["catalog"])})
    ctx["memo"][key] = best
    return best


def _near(toks: list, catalog: dict) -> str:
    """The label that shares the most words with what was written, to help a repair."""
    said = [_word(t["v"]) for t in toks if t["k"] == "word"]
    if not said:
        return ""
    best, most, top = None, 0, 0
    for p in _patterns_of(catalog):
        n = sum(1 for s in p["pat"] if "w" in s and s["w"] in said)
        sim = n / (p["words"] + len(said) - n)           # shared words over all words: long labels do not win by size
        if sim > top:
            top, most, best = sim, n, p
    if not best or most < min(2, len(said)):
        return ""
    text = " ".join(s.get("w") or ("<>" if s["kind"] == "bool" else "()" if s["kind"] == "value" else "[ v]") for s in best["pat"])
    return f' (closest: "{text}")'


# ── Writing blocks in Scratch's words ───────────────────────────────────

# Blocks whose Blockzie label is not what Scratch says: the green flag is an icon, and Blockzie's
# "delete this clone" reads "delete clone of".
SCRATCH_WORDS = {"event_whenflagclicked", "control_delete_this_clone"}
SHOWN = {"_random_": "random position", "_mouse_": "mouse-pointer", "_edge_": "edge", "_myself_": "myself", "_stage_": "Stage"}
BOOL = re.compile(r"(operator_(gt|lt|equals|and|or|not|contains|gtorequal|ltorequal|notequals|true)|"
                  r"sensing_(touchingobject|touchingcolor|coloristouchingcolor|keypressed|mousedown)|data_listcontainsitem)")
# Scratch's blocks that give a value. A list of blocks can show them in their brackets.
REPORTER = re.compile(r"(motion_(xposition|yposition|direction)|looks_(size|costumenumbername|backdropnumbername)|sound_volume|"
                      r"sensing_(answer|timer|mousex|mousey|loudness|username|dayssince2000|current|of|distanceto)|"
                      r"operator_(add|subtract|multiply|divide|random|join|letter_of|length|mod|round|mathop)|"
                      r"data_(itemoflist|lengthoflist|itemnumoflist))")


def wording(op: str, catalog: dict):
    """The words a block is written in, with its slots as in the editor's label: "move (STEPS) steps"."""
    if op == "control_if_else":
        op = "control_if"                              # written `if <> then`, `else`, `end`
    a, c = ALIASES.get(op), catalog.get(op)
    if isinstance(a, dict):
        return a["only"][0] if a["only"] else None
    label = c["label"] if c and c.get("label") and not re.search(r"%\d", c["label"]) else None
    return a[0] if a and (not label or op in SCRATCH_WORDS) else label


def _bracket(s) -> str:
    return re.sub(r"([\]\\])", r"\\\1", str(s))


def to_words(call: dict, catalog: dict, in_slot: bool = False):
    """A call in Scratch's words: {op: 'motion_movesteps', args: {STEPS: {num: 10}}} -> "move (10) steps".
    `in_slot` wraps a reporter in ( ) and a condition in < >. None when the block has no words."""
    text, c = wording(call["op"], catalog), catalog.get(call["op"])
    if not text or not c:
        return None

    def slot(m):
        name = m.group(1) or m.group(2)
        kind, v, enc = _slot_kind(c, name), call["args"].get(name), (c.get("inputs") or {}).get(name)
        if not v:
            if kind == "bool":
                return "<>"
            if kind == "value":
                return "[]" if enc.get("prim") in (10, 9) else "()"
            return "[ v]"
        if v.get("call"):
            return to_words(v["call"], catalog, True) or "()"
        plain = v["str"] if _has(v, "str") else v["num"] if _has(v, "num") else v.get("name")
        if kind == "name":
            return "[" + _bracket(plain) + " v]"
        if kind in ("menu", "field"):
            ch = (c.get("choices") or {}).get(name)
            return "[" + _bracket(SHOWN.get(plain) or (str(plain).lower() if ch is not None else plain)) + " v]"
        if _has(v, "name"):
            return "(" + str(v["name"]) + ")"
        if isinstance(enc, dict) and enc.get("prim") in (10, 9) and not _num(plain):
            return "[" + _bracket(plain) + "]"
        return "(" + str(plain) + ")"

    text = re.sub(r" \?$", "?", re.sub(r"\(([A-Za-z0-9_]+)\)|\[([A-Za-z0-9_]+)\]", slot, text))
    if not in_slot:
        return text
    return "<" + text + ">" if BOOL.fullmatch(call["op"]) else "(" + text + ")"


def variables_in(program) -> dict:
    """Names a program sets as variables: in a text slot, `(name)` is that variable; any other name is text."""
    return {m.group(1).lower(): 1 for m in
            re.finditer(r"\b(?:set|change|show variable|hide variable)\s+\[([^\]]+?)\s+v\]", str(program), re.I)}


def strip_comment(s: str) -> str:
    """Everything after `//` outside brackets is a comment."""
    depth = 0
    for i in range(len(s) - 1):
        c = s[i]
        if c in "[(":
            depth += 1
        elif c in "])" and depth:
            depth -= 1
        elif not depth and c == "/" and s[i + 1] == "/":
            return s[:i].rstrip()
    return s


def parse_block_text(line, catalog: dict, vars_=None) -> dict:
    """{call} for a line in Scratch's words, or {why} it cannot be read. `vars_` is variables_in(program)."""
    r = _read(strip_comment(str(line).strip()), {"catalog": catalog, "vars": vars_, "memo": {}}, False)
    return {"call": r["call"]} if r.get("call") else {"why": r["why"]}
