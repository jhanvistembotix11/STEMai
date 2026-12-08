"""What the model is told, and how its reply is read.

The knowledge base (knowledge/, copied from GenZie): the instructions, block behaviour and program
shapes, the block catalog, the company projects, the extension list and Blockzie's library assets.
Each request gets the instructions, the editor's state, every block it may use, the closest
projects and shapes, and the library assets that fit.

Ported from GenZie (worker/knowledge.js, core/prompt.js, retrieve.js, patterns.js, assets.js,
reply.js); keep them in step.
"""
from __future__ import annotations

import json
import math
import re
from functools import lru_cache
from pathlib import Path

from app.blocks.blocktext import BOOL, REPORTER, SHOWN, to_words, variables_in, wording
from app.blocks.compiler import EXT_IDS, is_notation, read_line
from app.blocks.kits import kit_text

KNOWLEDGE = Path(__file__).parent / "knowledge"


def plain_text(v) -> str:
    """Blockzie keeps some names as <FormattedMessage> objects rather than strings."""
    if isinstance(v, str):
        return v
    if isinstance(v, dict):
        return ((v.get("props") or {}).get("defaultMessage")) or ""
    return ""


# ── Knowledge ────────────────────────────────────────────────────────────

def parse_patterns(text: str) -> list[dict]:
    """"## Title", "words: a, b", a sentence or two, then the blocks in Scratch's words, indented by four spaces."""
    out = []
    for block in re.split(r"\n(?=## )", str(text)):
        head = re.match(r"^##\s+(.+)", block)
        if not head:
            continue
        wm = re.search(r"^words:\s*(.+)$", block, re.M)
        words = [w.strip() for w in (wm.group(1) if wm else "").split(",") if w.strip()]
        blocks, about = [], []
        for line in block.split("\n")[1:]:
            if line.startswith("words:"):
                continue
            # Four spaces mark the blocks; a nested block is indented further, so only the first four go.
            if re.match(r"^ {4}\S", line) or re.match(r"^ {5,}\S", line) or (blocks and not line.strip()):
                blocks.append(re.sub(r"^ {4}", "", line))
            elif line.strip() and not blocks:
                about.append(line.strip())
        while blocks and not blocks[-1].strip():
            blocks.pop()
        if blocks:
            out.append({"name": head.group(1).strip(), "words": words, "about": " ".join(about),
                        "blocks": "\n".join(blocks)})
    return out


@lru_cache(maxsize=1)
def knowledge() -> dict:
    read = lambda n: (KNOWLEDGE / n).read_text(encoding="utf-8")
    catalog = json.loads(read("catalog.json"))
    # The notation cannot describe a custom block's inputs, so custom blocks are not offered.
    catalog = {op: c for op, c in catalog.items() if not re.match(r"procedures_|argument_reporter", op)}
    extensions = json.loads(read("extensions.json"))
    for x in extensions:
        EXT_IDS.add(x["id"])
    return {
        "instructions": read("INSTRUCTIONS.md"),
        "behaviour": read("BEHAVIOUR.md"),
        "patterns": parse_patterns(read("PATTERNS.md")),
        "catalog": catalog,
        # The company's core Scratch projects in Scratch's words (GenZie's SCOPE 'core').
        "examples": [json.loads(l) for l in read("core-examples.jsonl").split("\n") if l.strip()],
        "extensions": extensions,
        "assets": json.loads(read("assets.json")),
        # The STEMbotix kits' blocks and pins, from STEMai's Blockzie build (kit_catalog.mjs).
        "kits": json.loads(read("kits.json")),
        # Blockzie's kit test projects, one small program per part (GenZie's tools/kit-tests.mjs).
        "kit_tests": json.loads(read("kit-tests.json")),
    }


# ── Retrieval: the company projects closest to a request ────────────────
# ponytail: word overlap weighted by rarity, not embeddings. Fine for ~110 projects.

_STOP = set(("the and for with that this when then else make using use should will from into your you "
             "are was has have its can not but all any project activity code block blocks write diagram").split())


def _terms(s) -> set:
    return {re.sub(r"s$", "", w) for w in re.findall(r"[a-z0-9]+", str(s or "").lower())
            if len(w) > 2 and w not in _STOP}


def retrieve(prompt: str, examples: list, k: int) -> list:
    q = list(_terms(prompt))
    if not q or not examples:
        return []
    docs = [{"ex": ex, "title": _terms(ex["title"]), "body": _terms(ex["title"] + " " + (ex.get("description") or ""))}
            for ex in examples]
    df = {w: sum(1 for d in docs if w in d["body"]) for w in q}
    scored = []
    for d in docs:
        score, hits = 0.0, 0
        for w in q:
            if w not in d["body"]:
                continue
            hits += 1
            score += math.log((len(docs) + 1) / (df[w] + 0.5)) * (2 if w in d["title"] else 1)
        scored.append({"ex": d["ex"], "hits": hits, "score": score / math.sqrt(max(6, len(d["body"])))})
    # One shared word picks unrelated projects; one far behind the best is not close enough either.
    best = max((r["score"] for r in scored), default=0)
    keep = [r for r in scored if r["hits"] >= min(2, len(q)) and r["score"] >= best * 0.35]
    keep.sort(key=lambda r: -r["score"])
    return [r["ex"] for r in keep[:k]]


# ── Library assets and program shapes, picked by shared words ────────────

_ASSET_STOP = set(("the and with for that this from into when then will your you its are was use using make add "
                   "get put out all any each per has have can she her him his they them there here what which who how "
                   "over under about like also one two new old same other some more most").split())


def _word_set(text) -> set:
    return {re.sub(r"(ies|es|s)$", "", w) for w in re.split(r"[^a-z0-9]+", str(text).lower())
            if len(w) > 2 and w not in _ASSET_STOP}


def pick_assets(query: str, items: list, n: int) -> list:
    q = _word_set(query)
    scored = []
    for a in items:
        name, words = _word_set(a["name"]), _word_set(" ".join(a.get("words", [])))
        score = sum(3 if w in name else 1 if w in words else 0 for w in q)
        if score > 0:
            scored.append((score, a))
    scored.sort(key=lambda x: -x[0])
    return [a for _, a in scored[:n]]


def find_asset(items: list, name: str):
    k = re.sub(r"\s+", "", str(name).lower())
    return next((a for a in items if re.sub(r"\s+", "", a["name"].lower()) == k), None)


def assets_text(assets: dict, query: str) -> str:
    if not assets:
        return ""
    b, s = pick_assets(query, assets["backdrops"], 6), pick_assets(query, assets["sprites"], 8)
    lines = ["## Library backdrops and sprites", "",
             f"Blockzie has a library of {len(assets['backdrops'])} backdrops and {len(assets['sprites'])} sprites. "
             "When the request wants a look (a theme, a place, a character, an object), add the ones that fit under SETUP "
             "with `backdrops:` and `sprites:` lines, using their exact names. An added backdrop is switched to with "
             "looks_switchbackdropto and its name. An added sprite comes with its own costumes; write its scripts under a "
             "### heading with its name, or add it as another name with `sprites: Button2 as Yes` and use ### Yes. "
             "A sprite that is not from the library starts as a copy of the open sprite."]
    if b:
        lines += ["", "Backdrops that fit this request: " + "; ".join(
            f"{a['name']} ({', '.join(a['words'][:6])})" for a in b)]
    if s:
        lines += ["", "Sprites that fit this request: " + "; ".join(
            f"{a['name']} (costumes: {', '.join(a['costumes'][:4])})" for a in s)]
    return "\n".join(lines)


def patterns_text(patterns: list, query: str, n: int = 2) -> str:
    fit = pick_assets(query, patterns or [], n)
    if not fit:
        return ""
    out = ["## Shapes that fit this request", "",
           "These are correct structures, not examples to copy word for word. Take the shape and change the "
           "names, numbers and messages to what the student asked for. Leave out any part the request does not need."]
    for p in fit:
        out.append(f"\n### {p['name']}\n" + (p["about"] + "\n" if p["about"] else "") + "\n" + p["blocks"])
    return "\n".join(out)


# ── The prompt ───────────────────────────────────────────────────────────

# Scratch's own categories, in palette order, and Blockzie blocks that are not Scratch's.
GROUPS = [("event", "Events"), ("motion", "Motion"), ("looks", "Looks"), ("sound", "Sound"), ("control", "Control"),
          ("sensing", "Sensing"), ("operator", "Operators"), ("data", "Variables and lists"), ("pen", "Pen")]
NOT_SCRATCH = re.compile(r"control_(switch|case|case_next|default|return)|event_whenarduinobegin|operator_true")
CORE_OP = re.compile(r"(event|motion|looks|sound|control|sensing|operator|data|pen)_")


def in_scope(op: str, also=None) -> bool:
    """The blocks the prompt offers: Scratch's own and the pen (GenZie's SCOPE 'core', the only one
    STEMai uses), and a kit's blocks for a kit request (`also`: {opcode: its palette group, or None})."""
    if also and op in also:
        return True
    return bool(CORE_OP.match(op)) and not NOT_SCRATCH.fullmatch(op)


def _boards_in_scope(boards: list, kit) -> list:
    """No board is offered for a Scratch program; a kit request is offered its kit's board."""
    if not kit:
        return []
    own = next((d for d in boards if d.get("deviceId") == kit["id"]), None)
    return [{"deviceId": kit["id"], "name": kit["name"], "programMode": (own and own.get("programMode")) or ["realtime", "upload"]}]


def catalog_text(catalog: dict, only=None, also=None) -> str:
    """One line per placeable block, in Scratch's words, with its dropdown choices: "go to [ v]
    ([ v]: random position, mouse-pointer)". Grouped by category. `only` limits it to some opcodes;
    `also` adds a kit's (see in_scope)."""
    seen, groups = set(), {}
    for op, c in catalog.items():
        # LEGACY blocks are hidden in Blockzie's palette; each has a newer block that replaces it.
        if c.get("shadow_only") or re.match(r"LEGACY\b", c.get("label") or "", re.I) or \
                (op not in only if only is not None else not in_scope(op, also)):
            continue
        # A block that gives a value is shown in its brackets, as it goes in a slot: (x position), <mouse down?>.
        line = to_words({"op": op, "args": {}}, catalog, bool(BOOL.fullmatch(op) or REPORTER.fullmatch(op)))
        if not line or line in seen:                   # no words to write it in, or an if-else (`if`, `else`, `end`)
            continue
        seen.add(line)
        lists = []
        ch, hints = c.get("choices") or {}, c.get("hints") or {}
        for h in re.findall(r"[(\[][A-Za-z0-9_]+[)\]]", wording(op, catalog)):
            n = h[1:-1]
            lst = ch.get(n) if ch.get(n) is not None else hints.get(n)
            # Older editor reports carry a menu action's source code as a choice: only short plain values are choices.
            lst = [SHOWN.get(v) or (str(v).lower() if ch.get(n) is not None else v)
                   for v in (lst or []) if v and len(str(v)) <= 40 and not re.search(r"[\n{}]", str(v))]
            if lst:
                lists.append(", ".join(map(str, lst[:14])) + (", …" if len(lst) > 14 else ""))
        if lists:
            line += "   (" + "; ".join(lists) + ")"
        g = (also or {}).get(op) or op.split("_")[0]
        groups.setdefault(g, []).append(line)
    names = dict(GROUPS)
    order = [g for g, _ in GROUPS] + [g for g in groups if g not in names]
    return "\n\n".join(f"### {names.get(g, g)}\n" + "\n".join(groups[g]) for g in order if g in groups)


HOW = "\n".join([
    "## How to work", "",
    "Think efficiently. Every block you may use is listed below in its own words with its dropdown choices, "
    "so do not spend thinking on recalling or re-checking blocks.",
    "1. List the behaviours the description asks for, with their details: keys, speeds, scores, thresholds, timings, messages, what happens at the start and at the end.",
    "2. Decide the setup: the extensions it needs (pen, to draw).",
    "3. Decide the fewest sprites that can do it, and each one's scripts: the hat that starts it, its loops, the broadcasts between scripts, the variables they share.",
    "4. Write the blocks exactly as they are listed, with a listed choice wherever choices are shown.",
    "5. Check the program once: every behaviour from step 1 is there, and everything the student should see really appears on the stage. Then reply.",
    "",
    "## Designing the program", "",
    "- Build what the student describes, the way they describe it. Keep their rules, players and controls: if the "
    "computer plays one side, do not make it two players; if they say draw, draw with the pen.",
    "- You cannot make costumes. A new sprite looks exactly like the open sprite, so anything the student must see "
    "as a shape (a grid, X and O marks, lines, bars, a board) is drawn with the pen extension, usually by one sprite, "
    "with positions worked out from numbers (a grid cell from mouse x and mouse y, a list item per cell).",
    "- A hidden sprite shows nothing. To show something without a visible sprite (a ball, a dot, a trail), hide the "
    "sprite and draw the thing with the pen at its position in every loop: erase all, go to the position, set the pen "
    "size, pen down, pen up. A program that draws starts by erasing all, and puts the pen down before every "
    "line or dot it draws: a pen that is up draws nothing.",
    "- Add a sprite only for something that must move, be touched or be clicked on its own; use clones for many copies "
    "of the same thing. A board game or a drawing usually needs one sprite.",
    "- The company projects below are shown for their block patterns. Copy a project's sprite layout only when it "
    "does the same kind of thing as the request.",
    "",
    "In the block list, () takes a number or a reporter, [] takes text, [ v] is a dropdown or a name, and <> "
    "takes a condition. The choices for a dropdown follow in brackets.",
    "",
    "## Your reply", "",
    "Reply in exactly this shape, with no code fences and nothing before or after it:", "",
    "MESSAGE",
    "2 to 5 short lines to the student in plain words, without block names: what the program does, and anything "
    "they must do themselves, such as which keys to press or where to click.", "",
    "PLAN",
    "- one short line per behaviour, saying how the program does it", "",
    "SETUP",
    "mode: realtime",
    "board: none",
    "extensions: extension ids from the list (pen, to draw), separated by commas, or none",
    "backdrops: library backdrop names, separated by commas, or none",
    "sprites: library sprite names, separated by commas, or none", "",
    "PROGRAM",
    "### SpriteName",
    "blocks in Scratch's words, one per line", "",
    "Rules for the reply:",
    "- Write the four headings exactly as MESSAGE, PLAN, SETUP and PROGRAM, each alone on its line, without # or numbers.",
    "- Under PROGRAM write only blocks, sprite headings, else, end and blank lines: no notes, plans or explanations. Every line is placed as a block.",
    "- Every script starts with its hat (when green flag clicked, when [space v] key pressed, …) at the start of a line; a hat never goes inside a loop. Leave a blank line between scripts.",
    "- forever, repeat (), repeat until <> and if <> then hold the indented lines under them and close with end. else splits an if in two.",
    "- A block that gives a value ((pick random () to ()), (answer), (x position)) is never a line of its own: put it in a slot, such as set [speed v] to (pick random (1) to (5)).",
    "- (name) reads a variable; set [name v] to () and change [name v] by () set it. Text goes in [ ], numbers in ( ). For more than two parts, nest join: (join [a] (join [b] [c])).",
    "- If the student only asks a question or wants advice, and no program is needed, reply with MESSAGE alone.",
    "- Put a ### heading before each sprite's scripts. Use the name of a sprite that already exists when it fits. A new name adds a new sprite, which starts as a copy of the sprite that is open. Use ### Stage for scripts that belong to the stage.",
    "- Custom blocks (define) cannot be placed. For steps needed in several places, put them in a script that starts with when I receive [ v] and run it with broadcast [ v] and wait.",
    "- Keep the program as short as it can be while doing everything asked: share repeated steps through a broadcast or a loop instead of writing them out again.",
    "- If no block can do what is asked, write the line MISSING <what is needed> under PROGRAM instead of inventing a block.",
])


def state_text(st: dict, extensions=None, device_exts=None, kit=None) -> str:
    """The editor right now, the board a kit request may choose, and the extensions that may be added.
    (`device_exts`, the upload-mode extensions, are only offered under GenZie's SCOPE 'all'.)"""
    boards = st.get("boards") or []
    board = next((d for d in boards if d.get("deviceId") == st.get("board")), None)
    sprites, costumes = st.get("sprites") or [], st.get("costumes") or {}
    lines = ["## The editor right now", "",
             "- Mode: " + ("realtime. The program runs on the computer, with the stage and sprites."
                           if st.get("realtime", True)
                           else "upload. The program is uploaded to the board and runs there; sprites and the stage do nothing."),
             "- Board: " + (f"{plain_text(board['name']) if board else st['board']} ({st['board']})" if st.get("board") else "none"),
             "- Sprites: " + (", ".join(f"{n} (open now)" if n == st.get("editing") else n for n in sprites) or "none"),
             "- Backdrops: " + ", ".join(costumes.get("Stage") or []),
             "- Costumes: " + ("; ".join(f"{n}: {', '.join(costumes.get(n) or [])}" for n in sprites) or "none"),
             "- Extensions added: " + (", ".join((st.get("exts") or []) + (st.get("deviceExts") or [])) or "none"),
             "- Variables: " + (", ".join(st.get("vars") or []) or "none")]
    offered = _boards_in_scope(boards, kit)
    if offered:
        lines += ["", "## Boards you can choose", ""]
        lines += [f"{d['deviceId']}: {plain_text(d.get('name'))} (modes: {', '.join(d.get('programMode') or ['realtime'])})"
                  for d in offered]
    extensions = [x for x in extensions or [] if in_scope(x["id"] + "_")]
    if extensions:
        lines += ["", "## Extensions you can add", ""]
        lines += [f"{x['id']}: {x['name']}" + (f" — {x['description']}" if x.get("description") else "") for x in extensions]
    return "\n".join(lines)


# The biggest project is a 146,000-character test program; the first screenful teaches as much.
EXAMPLE_CHARS = 4000


def _clip(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    cut = text.rfind("\n", 0, limit + 1)
    return text[:cut if cut > 0 else limit] + "\n(the rest of this project is left out)\n"


def canvas_section(text: str) -> str:
    """The program on the canvas: the model changes it instead of starting over. The page replaces the
    scripts of every sprite a reply writes and leaves the others alone."""
    return "\n".join(["## The student's program now", "",
                      "This is on the canvas now, in Scratch's words:", "", text, "",
                      "If the request changes, fixes or adds to this program, keep everything it does that the student did not "
                      "ask to change. Write each sprite you change in full, its old scripts included: the scripts under a "
                      "sprite's heading replace all of that sprite's scripts. Leave out the sprites you do not change. "
                      "If the request is for a different program, write it as usual."])


# Read last, just before the model writes: the reasoning mistakes real builds made
# (knowledge/BEHAVIOUR.md has the rules; quality.py mistakes() catches the same ones afterwards).
CHECKLIST = "\n".join([
    "## Before you reply, check", "",
    "- Scripts that move, turn, draw, stamp, say or are clicked belong to a sprite, never to ### Stage: the stage cannot do any of that.",
    "- Every pen drawing has pen down before it moves, and erase all at the start.",
    "- What the student typed is the reporter (answer), never the text [answer]. The same for (x position), (timer) and every variable: (score), not [score].",
    "- Nothing comes after forever or stop [all v] in the same script: it would never run.",
    "- A sprite the student must click is shown, not hidden, at that moment.",
    "- Every broadcast has a when I receive script, and every when I receive is broadcast somewhere.",
    "- Counts and numbers are exactly the ones asked for: repeat (4) for four sides, not 3 or 5.",
])


def system_prompt(K: dict, st: dict, catalog: dict, query: str, device_exts, canvas: str = "", kit=None) -> tuple[str, list]:
    """`canvas`: the program on the canvas in Scratch's words ('' when empty); `kit`: the kit the request is for, or None."""
    picks = retrieve(query, K["examples"], 3)
    shapes = patterns_text(K["patterns"], query, 2)
    shown = []
    for e in picks:
        head = f"#### {e['title']}\nWhat it does: {e.get('description') or '(no description)'}\nMode: {e.get('mode') or 'unknown'}\n"
        body = ""
        for sp in e["sprites"]:
            # Custom-block scripts cannot be placed, so they must not be copied either.
            scripts = [x for x in sp["scripts"] if "procedures_" not in x]
            if scripts:
                body += f"\n### {sp['name']}\n" + "\n\n".join(scripts) + "\n"
        shown.append(head + _clip(body, EXAMPLE_CHARS))
    # A kit request may choose the kit's board and upload mode, and sees the kit's blocks by part.
    how, also = HOW, None
    if kit:
        how = (HOW.replace("\nmode: realtime\nboard: none\n", f"\nmode: upload or realtime\nboard: {kit['id']}\n")
               .replace("which keys to press or where to click.", "what to plug into which pin or port."))
        names = {c["id"]: f"{kit['name']}: {c['name']}" for c in kit["categories"]}
        also = {"event_whenarduinobegin": None}
        for op in kit["blocks"]:
            also[op] = names.get(op.split("_")[1]) or kit["name"]
    system = (K["instructions"] + ("\n\n" + K["behaviour"] if K["behaviour"] else "") + "\n\n" + how + "\n\n"
              + (kit_text(kit, retrieve(query, K["kit_tests"].get(kit["id"], []), 2)) + "\n\n" if kit else "")
              + state_text(st, K["extensions"], device_exts, kit)
              + ("\n\n" + assets_text(K["assets"], query) if st.get("realtime", True) is not False else "")
              + ("\n\n" + shapes if shapes else "")
              + "\n\n## Blocks available in this editor\n\n" + catalog_text(catalog, None, also)
              + ("\n\n## Closest company projects\n\n" + "\n".join(shown) if shown else "")
              + ("\n\n" + canvas_section(canvas) if canvas else "")
              + "\n\n" + CHECKLIST)
    return system, picks


# Check my program: no program is written, so no block list or examples, and the model answers in
# seconds. The student is 8 to 14; blocks are named the way they look. Ported from GenZie
# (worker/core/prompt.js EXPLAIN); keep the two in step.
EXPLAIN = "\n".join([
    "You check Scratch programs for students aged 8 to 14 and explain them in plain, friendly words.",
    "You get the student's program in Scratch's words (a ### heading per sprite, then its scripts, one block per line, "
    "indented inside loops and ifs), and sometimes what the student wants it to do.", "",
    "How to check it:",
    "1. Follow each script from its hat, block by block, and work out what really happens when it runs: when the green flag "
    "is clicked, when keys are pressed, when sprites are clicked, when messages are broadcast.",
    "2. Read every value: numbers, keys, texts, choices. Do not assume a value is right; check it against what the student wants.",
    "3. Look for the mistakes beginners make: a script with no hat, blocks after forever or stop all, a sprite clicked "
    "while hidden, the pen never put down, the text [answer] instead of the (answer) block, a variable read before it is set, "
    "a broadcast nobody receives, scripts that fight over the same sprite, the stage asked to move or draw, an off-by-one count.",
    "4. Compare what the program does with what the student said they want.", "",
    "Reply in exactly these three parts, each heading on its own line:", "",
    "**What your program does**",
    'A short step-by-step story of what happens, naming blocks by what they say on screen ("the move (10) steps block inside the forever loop").', "",
    "**Problems**",
    "A numbered list. For each: which block (by its words and where it is), what it does now, and what goes wrong. "
    'Write "None found" only if you checked every block and value.', "",
    "**How to fix it**",
    "A numbered list of exact changes in plain words: which block to add, remove, move or change, and to what value. "
    'If you found no problems, write only "Nothing to fix. Well done!" and suggest nothing.', "",
    "Rules: no code fences, no JSON, no block ids or internal names. Be kind and encouraging, and keep it short. "
    "If the student asks about something that is not their Scratch program, say you can only help with their Scratch project.",
])


def fix_request(problems: list, added_ops: list, catalog: dict, st: dict, device_exts) -> str:
    return "\n".join([
        "Your program could not be placed as written, or would not work when run.",
        ("\nThe setup is done, and it added these blocks:\n\n" + catalog_text(catalog, added_ops)) if added_ops else "",
        "\n" + state_text(st, None, device_exts),
        "\n## Problems\n\n" + "\n".join("- " + p for p in problems),
        "\nThink briefly about why each problem happened. Then reply again in the same shape (MESSAGE, PLAN, SETUP, PROGRAM) "
        "with the whole corrected program. The student sees only this new MESSAGE: keep everything the first one told them "
        "(such as a pin that does not exist and the one used instead), changing only what the fix changes.",
    ])


# ── The model's reply: MESSAGE, PLAN, SETUP, PROGRAM ─────────────────────

# Headings the models write: "PROGRAM", "## PROGRAM", "### PROGRAM (notation)", "4. **SETUP:**".
HEADING = re.compile(r"^\s*(?:#{1,6}\s*)?(?:\d+[.)]\s*)?(?:\*\*)?\s*(MESSAGE|PLAN|SETUP|PROGRAM)\s*(?:\([^)]*\))?"
                     r"\s*(?:\*\*)?\s*:?\s*(?:\*\*)?\s*$", re.I)
# A sprite heading or a block line (`opcode` alone, or followed by NAME=).
NOTATION = re.compile(r"^\s*(?:#{3,}\s*\S|[a-z][a-z0-9]*_[A-Za-z]\w*(?:\s+[A-Za-z_]\w*=|\s*$))")


def parse_reply(text: str) -> dict:
    out = {"message": [], "plan": [], "mode": None, "board": None, "exts": [], "backdrops": [], "sprites": [],
           "program": "", "hasProgram": False}
    cur, prog, pre = None, [], []
    for line in re.sub(r"```[a-z]*", "", str(text), flags=re.I).split("\n"):
        h = HEADING.match(line)
        if h:
            cur = h.group(1).upper()
            if cur == "PROGRAM":
                out["hasProgram"] = True
            continue
        # A program written straight after the plan or setup, without its heading.
        if cur in ("PLAN", "SETUP") and NOTATION.match(line):
            cur = "PROGRAM"
            out["hasProgram"] = True
        if cur == "MESSAGE":
            if line.strip():
                out["message"].append(line.strip())
        elif cur == "PLAN":
            t = re.sub(r"^\s*(?:[-*•]|\d+[.)])\s*", "", line).strip()
            if t:
                out["plan"].append(t)
        elif cur == "SETUP":
            m = re.match(r"^\s*-?\s*(mode|board|extensions?|backdrops?|sprites?)\s*:\s*(.*)$", re.sub(r"[`*]", "", line), re.I)
            if not m:
                continue
            v = m.group(2).strip()
            none = bool(re.fullmatch(r"(none|no|n/a|-)?\.?", v, re.I))
            key = m.group(1).lower()
            if key.startswith("mode"):
                out["mode"] = "upload" if re.search("upload", v, re.I) else "realtime" if re.search("realtime", v, re.I) else None
            elif key.startswith("board"):
                out["board"] = None if none else re.split(r"[\s(,]", v)[0]
            elif key.startswith("ext"):
                out["exts"] = [] if none else [x for x in re.split(r"[,\s]+", v) if x and x.lower() != "none"]
            else:
                names = [] if none else [x.strip() for x in v.split(",") if x.strip() and x.strip().lower() != "none"]
                if key.startswith("backdrop"):
                    out["backdrops"] = names
                else:
                    out["sprites"] = [{"name": a[0].strip(), "as": (a[1] if len(a) > 1 else a[0]).strip()}
                                      for a in (re.split(r"\s+as\s+", x, flags=re.I) for x in names)]
        elif cur == "PROGRAM":
            prog.append(line)
        else:
            pre.append(line)
    out["program"] = "\n".join(prog) if cur else "\n".join(pre)
    if not cur and out["program"].strip():
        out["hasProgram"] = True
    return out


def exts_used(program: str, loaded: list, catalog: dict | None = None) -> list:
    """Realtime extensions a program uses but did not ask for under SETUP."""
    ids = []

    def add(op):
        p = op.split("_")[0]
        if p in EXT_IDS and p not in loaded and p not in ids:
            ids.append(p)

    for op in re.findall(r"\b[A-Za-z][A-Za-z0-9]*_\w+", str(program)):
        add(op)
    # Lines in Scratch's words (`pen down`) name no opcode: read them to find their blocks.
    if catalog:
        vars_ = variables_in(program)

        def walk(call):
            if call:
                add(call["op"])
                for a in call["args"].values():
                    walk(a.get("call"))

        for line in str(program).split("\n"):
            if line.strip() and not is_notation(line):
                walk(read_line(line, catalog, vars_).get("call"))
    return ids
