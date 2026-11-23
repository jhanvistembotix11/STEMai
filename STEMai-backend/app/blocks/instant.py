"""Requests answered with no model at all.

A short request made of plain phrases ("when the flag is clicked, move 20 steps and say hello") is
matched against a table of set phrases and turned straight into the notation: no thinking, no
tokens, no invented block. All or nothing: if one clause does not match, or the program does not
compile against the editor's own blocks, the model takes over.

Ported from GenZie (worker/core/instant.js); keep the two in step.
"""
from __future__ import annotations

import re

NUM = r"(-?\d+(?:\.\d+)?)"
TEXT = r"""(?:"([^"]+)"|'([^']+)'|(.+?))"""

# (phrase, notation). $1.. are the groups; $t is the first non-empty group.
RULES = [
    # motion
    ("move " + NUM + "(?: steps?)?", "motion_movesteps STEPS=$1"),
    ("(?:turn|rotate)(?: right| clockwise)? " + NUM + "(?: degrees?)?", "motion_turnright DEGREES=$1"),
    ("(?:turn|rotate)(?: left| anti-?clockwise) " + NUM + "(?: degrees?)?", "motion_turnleft DEGREES=$1"),
    ("go to x:? " + NUM + ",? y:? " + NUM, "motion_gotoxy X=$1 Y=$2"),
    ("go to (?:the )?(?:centre|center|middle)(?: of the stage)?", "motion_gotoxy X=0 Y=0"),
    ("go to (?:a )?random(?: position| spot| place)?", 'motion_goto TO="_random_"'),
    ("go to (?:the )?mouse(?:-| )pointer", 'motion_goto TO="_mouse_"'),
    ("glide " + NUM + "(?: secs?| seconds?)? to x:? " + NUM + ",? y:? " + NUM, "motion_glidesecstoxy SECS=$1 X=$2 Y=$3"),
    ("glide " + NUM + "(?: secs?| seconds?)? to (?:the )?mouse(?:-| )pointer", 'motion_glideto SECS=$1 TO="_mouse_"'),
    ("glide " + NUM + "(?: secs?| seconds?)? to (?:a )?random(?: position| spot)?", 'motion_glideto SECS=$1 TO="_random_"'),
    ("point in direction " + NUM, "motion_pointindirection DIRECTION=$1"),
    ("point towards (?:the )?mouse(?:-| )pointer", 'motion_pointtowards TOWARDS="_mouse_"'),
    ("change x by " + NUM, "motion_changexby DX=$1"),
    ("change y by " + NUM, "motion_changeyby DY=$1"),
    ("set x to " + NUM, "motion_setx X=$1"),
    ("set y to " + NUM, "motion_sety Y=$1"),
    ("(?:if on edge,? )?bounce(?: if on edge)?", "motion_ifonedgebounce"),
    # looks
    ("say " + TEXT + " for " + NUM + "(?: secs?| seconds?)?", 'looks_sayforsecs MESSAGE="$t" SECS=$4'),
    ("say " + TEXT, 'looks_say MESSAGE="$t"'),
    ("think " + TEXT + " for " + NUM + "(?: secs?| seconds?)?", 'looks_thinkforsecs MESSAGE="$t" SECS=$4'),
    ("think " + TEXT, 'looks_think MESSAGE="$t"'),
    ("switch (?:the )?backdrop to " + TEXT, 'looks_switchbackdropto BACKDROP="$t"'),
    ("(?:switch to the )?next backdrop", "looks_nextbackdrop"),
    ("switch (?:the )?costume to " + TEXT, 'looks_switchcostumeto COSTUME="$t"'),
    ("(?:switch to the )?next costume", "looks_nextcostume"),
    ("change size by " + NUM, "looks_changesizeby CHANGE=$1"),
    ("set size to " + NUM + "(?: ?%| percent)?", "looks_setsizeto SIZE=$1"),
    ("change (?:the )?(\\w+) effect by " + NUM, 'looks_changeeffectby EFFECT="$1" CHANGE=$2'),
    ("set (?:the )?(\\w+) effect to " + NUM, 'looks_seteffectto EFFECT="$1" VALUE=$2'),
    ("clear (?:all )?(?:graphic )?effects", "looks_cleargraphiceffects"),
    ("show(?: the sprite)?", "looks_show"),
    ("hide(?: the sprite)?", "looks_hide"),
    ("go to (?:the )?front(?: layer)?", 'looks_gotofrontback FRONT_BACK="front"'),
    ("go to (?:the )?back(?: layer)?", 'looks_gotofrontback FRONT_BACK="back"'),
    # sound
    ("play (?:the )?sound " + TEXT + " until done", 'sound_playuntildone SOUND_MENU="$t"'),
    ("(?:play|start) (?:the )?sound " + TEXT, 'sound_play SOUND_MENU="$t"'),
    ("stop all sounds", "sound_stopallsounds"),
    ("change (?:the )?volume by " + NUM, "sound_changevolumeby VOLUME=$1"),
    ("set (?:the )?volume to " + NUM + "(?: ?%| percent)?", "sound_setvolumeto VOLUME=$1"),
    # pen
    ("(?:erase all|clear the (?:screen|stage|drawing)|clear everything)", "pen_clear"),
    ("(?:put the )?pen down", "pen_penDown"),
    ("(?:lift the pen|pen up)", "pen_penUp"),
    ("stamp", "pen_stamp"),
    ("set (?:the )?pen size to " + NUM, "pen_setPenSizeTo SIZE=$1"),
    ("change (?:the )?pen (?:colou?r|color) by " + NUM, 'pen_changePenColorParamBy COLOR_PARAM="color" VALUE=$1'),
    # control and events
    ("wait " + NUM + "(?: secs?| seconds?)?", "control_wait DURATION=$1"),
    ("stop (?:all|everything)", 'control_stop STOP_OPTION="all"'),
    ("(?:create|make) a clone of (?:myself|this sprite)", 'control_create_clone_of CLONE_OPTION="_myself_"'),
    ("delete this clone", "control_delete_this_clone"),
    ("broadcast " + TEXT + " and wait", "event_broadcastandwait BROADCAST_INPUT=[$t]"),
    ("broadcast " + TEXT, "event_broadcast BROADCAST_INPUT=[$t]"),
]

# Phrases that start a script.
HATS = [
    ("when (?:the )?(?:green )?flag (?:is )?clicked", "event_whenflagclicked"),
    ("when (?:i )?start(?: the program)?", "event_whenflagclicked"),
    ("when (?:the )?board starts", "event_whenarduinobegin"),
    ("when (?:the )?(.+?) key (?:is )?pressed", 'event_whenkeypressed KEY_OPTION="$1"'),
    ("when (?:i|you) press (?:the )?(.+?)(?: key)?", 'event_whenkeypressed KEY_OPTION="$1"'),
    ("when this sprite (?:is )?clicked", "event_whenthisspriteclicked"),
    ("when (?:the )?stage (?:is )?clicked", "event_whenstageclicked"),
    ("when i receive " + TEXT, "event_whenbroadcastreceived BROADCAST_OPTION=[$t]"),
]

# Clauses that put everything after them inside a loop.
LOOPS = [
    ("forever", "control_forever"),
    ("repeat " + NUM + "(?: times?)?", "control_repeat TIMES=$1"),
    ("(?:do (?:it|this) )?" + NUM + " times", "control_repeat TIMES=$1"),
]

LEAD = r"^(?:please |now |then |and |also )?"
MAX_CLAUSES = 8


def _fill(template: str, groups: list) -> str:
    """groups[0] is the whole match, like a JS match array."""
    t = next((g for g in groups[1:] if g is not None), "")
    out = template.replace("$t", t)
    return re.sub(r"\$(\d)", lambda m: (groups[int(m.group(1))] if int(m.group(1)) < len(groups)
                                        and groups[int(m.group(1))] is not None else ""), out)


def _groups(m) -> list:
    return [m.group(0)] + list(m.groups())


def _match(table, clause: str):
    for phrase, notation in table:
        m = re.search(LEAD + phrase + r"\.?$", clause, re.I)
        if m:
            return _fill(notation, _groups(m))
    return None


def _match_around(table, text: str, also_at_end: bool):
    """A phrase at the start of `text` ("forever move 10 steps"), or at the end for hats."""
    for phrase, notation in table:
        m = re.search(LEAD + "(?:" + phrase + r")[,:]?\s+(.+)$", text, re.I)
        if m:
            g = _groups(m)
            return {"line": _fill(notation, g[:-1]), "rest": g[-1]}
        if not also_at_end:
            continue
        m = re.search(r"^(.+?)[,]?\s+(?:" + phrase + r")\.?$", text, re.I)
        if m:
            g = _groups(m)
            return {"line": _fill(notation, [g[0]] + g[2:]), "rest": g[1]}
    return None


def _clauses(text: str) -> list[str]:
    text = re.sub(r"\s+", " ", str(text)).strip()
    return [c.strip() for c in re.split(r"\s*(?:[,;:.]|\band then\b|\bthen\b|\band\b|\n)\s*", text, flags=re.I)
            if c and c.strip()]


def instant_program(request: str, realtime: bool = True):
    """The program a request makes on its own, or None when anything about it is unclear."""
    text = re.sub(r"[.!]+$", "", re.sub(r"\s+", " ", str(request)).strip())
    if not text:
        return None
    hat, found = None, _match_around(HATS, text, True)
    if found:
        hat, text = found["line"], found["rest"]
    parts = _clauses(text)
    if not parts or len(parts) > MAX_CLAUSES:
        return None
    lines, loop, body = [], False, 0
    for clause in parts:
        line = _match(RULES, clause)
        if not line:
            whole = _match(LOOPS, clause)
            lp = {"line": whole, "rest": ""} if whole else _match_around(LOOPS, clause, False)
            if not lp or loop:
                return None
            loop = True
            lines.append(lp["line"])
            if not lp["rest"]:
                continue
            line = _match(RULES, lp["rest"])
            if not line:
                return None
        lines.append(("  " if loop else "") + line)
        body += 1
    if not body:
        return None
    if not hat:
        hat = "event_whenflagclicked" if realtime is not False else "event_whenarduinobegin"
    return "\n".join([hat] + lines)
