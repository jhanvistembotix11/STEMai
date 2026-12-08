"""The block builder: a request in, a program out.

A build is two steps, because the teacher's editor has to be set up in between:
  think   plan and write the program (phrase table first, else the model); return the setup it
          needs (board, mode, extensions, library assets)
  place   once the editor is set up, compile the program against the editor's real blocks, send
          what cannot be placed, or would not work, back to the model once, and return XML for the canvas

A request about the program on the canvas ("make it faster") changes that program: the page sends
the canvas and the model sees it in Scratch's words. A request for the hardware (LEDs, sensors,
motors) is a kit program: the model sees the kit's blocks and chooses its board.

Ported from GenZie (worker/brain.js, editor-data.js); keep them in step.
"""
from __future__ import annotations

import re

from app.blocks.blocktext import PEN_BLOCKS
from app.blocks.canvas import canvas_text
from app.blocks.compiler import call_text, clean_line, compile_know, parse_call, read_line, readable_program
from app.blocks.instant import instant_program
from app.blocks.kits import kit_for, pin_note, with_kit
from app.blocks.llm import EFFORT, ask
from app.blocks.prompt import EXPLAIN, exts_used, find_asset, fix_request, knowledge, parse_reply, system_prompt
from app.blocks.quality import mistakes

FAST_WORDS = 12        # a request this short is answered with thinking off
MAX_FIXES = 1          # extra model calls allowed to repair a program that could not be placed
LOWER = {"high": "medium", "medium": "low", "low": "low", "none": "none"}   # a fix thinks one step less


# ── What the editor reported (static/blockzie-builder.js describeEditor) ───

def _merge_catalog(base: dict, more: dict) -> dict:
    out = dict(base)
    for op, m in (more or {}).items():
        # Corpus encodings are exact already; the editor adds choices and labels. An editor label that
        # names its slots ("move (STEPS) steps") beats the knowledge base's "move %1 steps".
        named = m.get("label") and not re.search(r"%\d", m["label"])
        out[op] = {**base[op], "choices": m.get("choices"), "hints": m.get("hints"),
                   "label": m["label"] if named else base[op].get("label") or m.get("label")} if op in base else m
    return out


def live_catalog(base: dict, editor: dict = None) -> dict:
    """The knowledge base's blocks plus the editor's own, each with its palette text and choices."""
    editor = editor or {}
    merged, d, out = _merge_catalog({**PEN_BLOCKS, **base}, editor.get("catalog")), editor.get("described") or {}, {}
    for op, c in merged.items():
        if c.get("shadow_only"):
            out[op] = c
            continue
        own = d.get(op) or {}
        choices = {**(c.get("choices") or {}), **(own.get("choices") or {})}
        hints = {**(c.get("hints") or {}), **(own.get("hints") or {})}
        for n, enc in (c.get("inputs") or {}).items():
            m = d.get(enc["menu"]) if isinstance(enc, dict) and enc.get("menu") else None
            if m and (m.get("choices") or {}).get(enc.get("field")):
                choices[n] = m["choices"][enc["field"]]
            if m and (m.get("hints") or {}).get(enc.get("field")):
                hints[n] = m["hints"][enc["field"]]
        out[op] = {**c, "label": own.get("label") or c.get("label"), "choices": choices, "hints": hints}
    return out


def _has_editor(editor) -> bool:
    return bool(editor and editor.get("described"))


def shape_of(editor):
    """Each block's real connectors, for the compiler; None falls back to names."""
    if not _has_editor(editor):
        return None
    d = editor["described"]
    return lambda op: (d.get(op) or {}).get("shape")


def not_available(stacks: list, editor) -> list:
    """Block types in compiled XML that the editor has not registered."""
    if not _has_editor(editor):
        return []
    d, seen = editor["described"], []
    for s in stacks:
        for op in re.findall(r'\stype="([A-Za-z0-9_]+)"', s):
            if op not in d and op not in seen:
                seen.append(op)
    return seen


# ── The setup a reply needs ──────────────────────────────────────────────

# Names models put under SETUP extensions that are not extensions: block categories, and built-ins
# the program does not use (loading an unused videoSensing turns the camera on).
CATEGORY = re.compile(r"(motion|looks|sounds?|events?|control|sensing|operators?|data|variables|lists|my ?blocks)", re.I)
PREFIXED = ["pen", "music", "videoSensing", "text2speech", "translate"]


def _same(a, b) -> bool:
    return str(a or "").lower() == str(b or "").lower()


def _assets_for(parsed: dict, K: dict, ignored: list, catalog: dict) -> dict:
    A = K.get("assets") or {"backdrops": [], "sprites": []}
    out, seen = {"backdrops": [], "sprites": []}, set()

    def backdrop(name, quiet=False):
        a = find_asset(A["backdrops"], name)
        if not a:
            if not quiet:
                ignored.append(f"backdrop {name}")
            return
        if "b" + a["name"] in seen:
            return
        seen.add("b" + a["name"])
        out["backdrops"].append({"name": a["name"], **(a.get("item") or {})})

    def sprite(name, as_, quiet=False):
        a = find_asset(A["sprites"], name)
        if not a:
            if not quiet:
                ignored.append(f"sprite {name}")
            return
        if "s" + as_.lower() in seen:
            return
        seen.add("s" + as_.lower())
        out["sprites"].append({"as": as_, "item": a.get("item")})

    for n in parsed["backdrops"]:
        backdrop(n)
    for x in parsed["sprites"]:
        sprite(x["name"], x["as"])
    for line in str(parsed["program"]).split("\n"):
        h = re.match(r"^\s*#{2,}\s*(.+?)\s*$", line)
        if h:
            if not re.fullmatch(r"stage|backdrop", h.group(1), re.I):
                sprite(h.group(1), h.group(1), True)
            continue
        c = re.search("backdrop", line, re.I) and read_line(line, catalog).get("call")
        v = c and c["op"].startswith("looks_switchbackdropto") and c["args"].get("BACKDROP")
        if v and (v.get("str") or v.get("num") or v.get("name")):
            backdrop(v.get("str") or v.get("num") or v.get("name"), True)
    return out


def setup_for(parsed: dict, st: dict, K: dict) -> dict:
    """The editor's board, mode, extensions and library assets for a reply, including extensions
    the program uses without naming them. `extensions` names each realtime one for the page."""
    ignored, exts = [], []
    catalog = live_catalog(K["catalog"])        # reads lines written in Scratch's words
    for i in parsed["exts"]:
        unused = any(_same(p, i) for p in PREFIXED) and not re.search(r"\b" + re.escape(i) + "_", parsed["program"], re.I)
        if CATEGORY.fullmatch(i) or unused:
            ignored.append(i)
        else:
            exts.append(i)
    for i in exts_used(parsed["program"], st.get("exts") or [], catalog):
        if not any(_same(x, i) for x in exts):
            exts.append(i)
    realtime = parsed["mode"] == "realtime" if parsed["mode"] else st.get("realtime", True) is not False
    assets = _assets_for(parsed, K, ignored, catalog) if realtime else {"backdrops": [], "sprites": []}
    return {
        "setup": {"mode": parsed["mode"], "board": parsed["board"], "exts": exts,
                  "backdrops": assets["backdrops"], "sprites": assets["sprites"]},
        "ignored": ignored,
        "extensions": [{"id": x["id"], "name": x["name"]} for x in K["extensions"] if any(_same(i, x["id"]) for i in exts)],
    }


def missing_assets(setup: dict, st: dict) -> bool:
    backdrops = [b.lower() for b in ((st.get("costumes") or {}).get("Stage") or [])]
    sprites = [s.lower() for s in (st.get("sprites") or [])]
    return (any(b["name"].lower() not in backdrops for b in setup.get("backdrops") or [])
            or any(s["as"].lower() not in sprites for s in setup.get("sprites") or []))


def needs_setup(setup: dict, st: dict) -> bool:
    if setup.get("board") and not _same(setup["board"], st.get("board")):
        return True
    if setup.get("mode") and (setup["mode"] == "realtime") != (st.get("realtime", True) is not False):
        return True
    loaded = [str((x.get("extensionId") or x.get("id")) if isinstance(x, dict) else x).lower()
              for x in (st.get("exts") or []) + (st.get("deviceExts") or [])]
    if any(i.lower() not in loaded for i in setup["exts"]):
        return True
    return missing_assets(setup, st)


# ── think ────────────────────────────────────────────────────────────────

def _instant_reply(prompt: str, st: dict, catalog: dict, shape):
    """A reply from the phrase table, in the usual shape; None when it does not cover the request."""
    realtime = st.get("realtime", True) is not False
    program = instant_program(prompt, realtime)
    if not program:
        return None
    result = compile_know(program, catalog, shape)
    if not result["count"] or result["skipped"] or result["headless"]:
        return None
    steps = [f"- {call_text(c, catalog)}" for c in (parse_call(clean_line(l)) for l in program.split("\n")) if c]
    return "\n".join(["MESSAGE", "This one is built straight from your words, without asking the AI.",
                      "Press the green flag to run it." if realtime else "Upload it to the board to run it.",
                      "", "PLAN", *steps, "", "SETUP",
                      "mode: " + ("realtime" if realtime else "upload"), "board: " + (st.get("board") or "none"),
                      "extensions: none", "", "PROGRAM", program])


async def think(prompt: str, st: dict, editor: dict, device_exts: list, canvas: list, keys: list, emit) -> dict:
    """With a program on the canvas the model sees it, so "make it faster" or "fix my game" changes that
    program. A short request ("make a square with the pen") is answered without thinking: fast, and the
    check and repair round in place() still catch what goes wrong."""
    K = knowledge()
    kit = kit_for(prompt, st, K["kits"])
    catalog = with_kit(live_catalog(K["catalog"], editor), kit)
    now = canvas_text(canvas, catalog)
    fast = len(prompt.split()) <= FAST_WORDS
    effort = "none" if fast else EFFORT
    system, picks = system_prompt(K, st, catalog, prompt, device_exts or [], now, kit)
    messages = [{"role": "system", "content": system}, {"role": "user", "content": prompt}]

    # The phrase table writes new Scratch programs only: a request about the canvas or a kit goes to the model.
    reply = _instant_reply(prompt, st, catalog, shape_of(editor)) if not now and not kit else None
    call = {"reply": reply, "model": None, "wrapped": False}
    if not reply:
        await emit({"t": "phase", "phase": "writing" if fast else "thinking"})
        call = await ask(messages, keys, effort, emit)
    parsed = parse_reply(call["reply"])
    out = {"call": call, "parsed": parsed, "messages": messages, "effort": effort, "instant": bool(reply),
           "catalog_ops": list(catalog), "picks": [p["id"] for p in picks], "edited": bool(now),
           "kit": kit["id"] if kit else None, "prompt": prompt}
    if not parsed["hasProgram"] and parsed["message"]:
        out["answer"] = True          # a question gets an answer in the chat, not a program
        return out
    out.update(setup_for(parsed, st, K))
    return out


# ── Check my program ─────────────────────────────────────────────────────

async def explain(goal: str, editor: dict, canvas: list, keys: list, emit) -> dict:
    """The program on the canvas explained: what it does, what goes wrong, how to fix it. One call with
    thinking off, so it takes seconds. `goal` (optional) is what the student wants it to do.
    Returns {"empty": True} when nothing is on the canvas (no model is asked), else {"lines": [...]}."""
    catalog = live_catalog(knowledge()["catalog"], editor)
    now = canvas_text(canvas, catalog)
    if not now.strip():
        return {"empty": True}
    goal = (goal or "").strip()
    messages = [{"role": "system", "content": EXPLAIN},
                {"role": "user", "content": "## My program\n\n" + now + ("\n\n## What I want it to do\n\n" + goal if goal else "")}]
    await emit({"t": "phase", "phase": "writing"})
    call = await ask(messages, keys, "none", emit)
    # Markdown headings ("## Problems") become plain lines; blank lines go.
    lines = [re.sub(r"^#{1,6}\s*", "", l).rstrip() for l in call["reply"].split("\n")]
    return {"lines": [l for l in lines if l.strip()], "model": call["model"]}


# ── place ────────────────────────────────────────────────────────────────

async def place(session: dict, st: dict, editor: dict, device_exts: list, setup_problems: list, keys: list, emit) -> dict:
    """Returns {first, fix, final} or, when a fixed program needs more setup, {again, first, fix}."""
    K = knowledge()
    kit = K["kits"].get(session.get("kit") or "")
    catalog = with_kit(live_catalog(K["catalog"], editor), kit)
    added = [op for op in catalog if op not in session["before"]]
    shape = shape_of(editor)
    # The hat a script gets when the model left it without one and the repair did not fix it.
    default_hat = "event_whenflagclicked" if st.get("realtime", True) is not False else "event_whenarduinobegin"

    def settle(reply, problems_in, add_hat=False):
        parsed = parse_reply(reply)
        result = compile_know(parsed["program"], catalog, shape, default_hat if add_hat else None)
        problems = list(problems_in or []) + result["skipped"]
        for op in result["headless"]:
            problems.append(f"The script that starts with {op} has no hat block above it, so it never runs. Start it with a hat.")
        missing = not_available(result["stacks"], editor)
        if missing:
            problems.append("These blocks are not available with the current board, mode and extensions: " + ", ".join(missing))
        if result["missing"] and added:
            problems.append(f"You wrote MISSING {result['missing']}, but the setup has just added the blocks listed above.")
        if not result["count"] and not result["missing"]:
            problems.append("No usable program lines came back under PROGRAM.")
        # A program that places but cannot work (the stage asked to move, the text [answer], a hidden
        # sprite waiting for a click…) goes to the repair round too: success is a program that works.
        problems += mistakes(result)
        return {"reply": reply, "parsed": parsed, "result": result, "problems": problems}

    first = settle(session["reply"], setup_problems)
    best, fix = (first if first["result"]["count"] else None), None
    hopeless = first["result"]["missing"] and not first["result"]["count"] and not added
    if first["problems"] and session["round"] < MAX_FIXES and not hopeless:
        await emit({"t": "phase", "phase": "fixing"})
        messages = session["messages"] + [
            {"role": "assistant", "content": session["reply"]},
            {"role": "user", "content": fix_request(first["problems"], added, catalog, st, device_exts or [])}]
        try:
            fix = await ask(messages, keys, LOWER.get(session["effort"], "low"), emit)
            need = setup_for(parse_reply(fix["reply"]), st, K)
            if needs_setup(need["setup"], st):
                need["session"] = {"messages": messages, "reply": fix["reply"], "round": session["round"] + 1,
                                   "before": list(catalog), "effort": session["effort"], "kit": session.get("kit")}
                return {"again": need, "first": first, "fix": fix}
            second = settle(fix["reply"], [])
            fix["problems"] = second["problems"]
            if second["result"]["count"] and (not best or len(second["problems"]) <= len(best["problems"])):
                best = second
        except Exception as e:  # the program from before the fix is placed
            if not best or getattr(e, "code", None) in ("stopped", "needs_key"):
                raise
            fix = {"error": str(e)}
    final = best or first
    # Still no hat after the repair round: add one, so the teacher gets a program that runs.
    if final["result"]["headless"]:
        with_hat = settle(final["reply"], [], True)
        if with_hat["result"]["count"] >= final["result"]["count"]:
            final = with_hat
    final["parsed"]["message"] = pin_note(kit, session.get("prompt") or "", final["parsed"]["program"], final["parsed"]["message"])
    return {"first": first, "fix": fix, "final": final}


async def steps(out: dict, st: dict, editor: dict, device_exts: list, keys: list, emit) -> dict:
    """Students build by hand, so nothing is set up or placed; but the program they are shown gets the
    same check and repair round as a teacher's build. Blocks of the extensions and the kit the setup
    names count as available: the student adds those first."""
    K = knowledge()
    catalog = with_kit(live_catalog(K["catalog"], editor), K["kits"].get(out.get("kit") or ""))
    exts = [e.lower() + "_" for e in out["setup"]["exts"]] + (["arduino_", "event_whenarduinobegin"] if out.get("kit") else [])
    described = dict((editor or {}).get("described") or {})
    if described:
        for op in catalog:
            if any(op.lower().startswith(e) for e in exts):
                described.setdefault(op, {})
        editor = {**editor, "described": described}
    session = {"messages": out["messages"], "reply": out["call"]["reply"], "round": 0,
               "before": out["catalog_ops"], "effort": out["effort"], "kit": out.get("kit"), "prompt": out.get("prompt", "")}
    r = await place(session, st, editor, device_exts, [], keys, emit)
    parsed = parse_reply(r["fix"]["reply"]) if r.get("again") else r["final"]["parsed"]   # pin_note's message kept
    need = setup_for(parsed, st, K)
    return {"message": parsed["message"] or out["parsed"]["message"], "plan": parsed["plan"] or out["parsed"]["plan"],
            "setup": need["setup"], "extensions": need["extensions"],
            "program": readable_program(parsed["program"], catalog)}


def for_page(result: dict) -> dict:
    """What the page needs to place a program: XML per sprite, the names to declare, and counts."""
    return {"sprites": [{"name": s["name"], "stacks": s["stacks"]} for s in result["sprites"]],
            "stacks": result["stacks"], "vars": result["vars"], "casts": result["casts"], "lists": result["lists"],
            "count": result["count"], "rehomed": result["rehomed"], "orphans": result["orphans"],
            "leftOut": len(result["skipped"])}
