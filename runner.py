import asyncio
import base64
import contextlib
import copy
import hashlib
import json
import logging
import re
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal, TypedDict

from clients import VendorDown
from langgraph.graph import END, START, StateGraph

_LOG = logging.getLogger("harness-lab")
_PASSWORD_FIELD = "input[type=password]"

StopReason = Literal[
    "scenario_complete",
    # Every milestone MET, but at least one of them was true on arrival and
    # nothing the agent did made it so. Measured: a scenario selected a
    # filter, never pressed Apply -- the end-of-run still shows "Apply
    # filters (1)" enabled -- and reported scenario_complete. A green nobody
    # has reason to doubt is the worst thing a grading harness can produce.
    "unproven",
    "unmet",
    "navigator_stuck",
    "unsupported_widget",
    "unrecoverable",
    "budget",
    "credentials",
]


class Milestone(TypedDict):
    id: str
    description: str
    hint: str
    assertion: dict
    before: list[dict]


class JourneySpec(TypedDict):
    goal: str
    start_path: str
    actor: str
    actors: dict[str, dict]
    bindings: dict[str, str]
    milestones: list[Milestone]
    ui_md: str
    k: int
    text_trim: int
    max_steps: int
    per_milestone_steps: int
    headed: bool


class LabEvent(TypedDict):
    run_id: str
    tick: int
    node: str
    payload: dict
    ts: str


class RunResult(TypedDict):
    stop_reason: StopReason
    verdicts: list[dict]
    events: list[LabEvent]
    totals: dict
    assertion_doubt: dict
    hint_override: dict


_SNAPSHOT = (Path(__file__).parent / "snapshot.js").read_text(encoding="utf-8")


async def _evaluate_snapshot(cdp):
    raw = await cdp.send("Runtime.evaluate", {
        "expression": _SNAPSHOT,
        "returnByValue": True,
    })
    return raw["result"]["value"]


async def observe(page, cdp) -> dict:
    value = await _evaluate_snapshot(cdp)
    if value is None:
        value = await _evaluate_snapshot(cdp)
    if not isinstance(value, dict):
        raise RuntimeError("snapshot.js returned no object")
    return value


_FIELD_HOLDS = """(wanted) =>
  [...document.querySelectorAll('input, textarea, select')]
    .filter(e => String(e.value ?? '').includes(wanted)).length"""


async def _where_typed(page, value: str) -> str:
    """An edit lands in a field, and get_by_text cannot see one.

    An input's value is a property, not text content and not the `value`
    ATTRIBUTE either -- which still reads whatever the markup shipped with.
    So a freshly typed 137 is invisible to every text-based check until
    something saves it and the app re-renders it as a cell. Both count.
    """
    found = await page.get_by_text(value, exact=False).count()
    if found:
        return f"visible on the page, count {found}"
    with contextlib.suppress(Exception):
        held = await page.evaluate(_FIELD_HOLDS, value)
        if held:
            return f"held in {held} field(s)"
    return ""


def _tier1(met: bool, detail: str) -> dict:
    return {"verdict": "MET" if met else "NOT_YET", "tier": 1, "detail": detail}


async def adjudicate_structural(
    page, assertion: dict, captures: dict, typed=None,
) -> dict:
    kind = assertion.get("kind")
    if kind == "typed_visible":
        # The value lived in two places -- the thing that types it and the
        # thing that checks it -- and the operator had to keep them equal by
        # hand, which also meant deciding the value before seeing the app.
        written = [one for one in (typed or []) if str(one).strip()]
        if not written:
            return _tier1(False, "nothing typed yet")
        for one in reversed(written):
            where = await _where_typed(page, str(one))
            if where:
                return _tier1(True, f"typed {one!r} {where}")
        return _tier1(
            False, f"typed {written[-1]!r} is neither on the page nor in a field"
        )
    if kind == "text_visible":
        text = assertion["text"]
        found = await page.get_by_text(text, exact=False).count()
        return _tier1(found > 0, f"text {text!r} visible count {found}")
    if kind == "text_absent":
        text = assertion["text"]
        found = await page.get_by_text(text, exact=False).count()
        return _tier1(found == 0, f"text {text!r} absent count {found}")
    if kind == "password_count":
        expected = assertion["count"]
        found = await page.locator(_PASSWORD_FIELD).count()
        detail = f"password count {found}, expected {expected}"
        return _tier1(found == expected, detail)
    if kind == "all":
        details: list[str] = []
        met = True
        for child in assertion["of"]:
            child_result = await adjudicate_structural(
                page, child, captures, typed,
            )
            details.append(child_result["detail"])
            if child_result["verdict"] != "MET":
                met = False
        return _tier1(met, "; ".join(details))
    if kind == "capture":
        text = assertion.get("text")
        if assertion.get("what") != "text" or not isinstance(text, str):
            raise ValueError("capture requires what 'text' and a string text")
        found = await page.get_by_text(text).count()
        captures[assertion["name"]] = found
        return _tier1(True, f"captured {assertion['name']}={found}")
    if kind == "compare_capture":
        op = assertion["op"]
        if op not in ("eq", "neq"):
            raise ValueError(f"compare_capture op must be eq or neq, got {op!r}")
        name = assertion["name"]
        actual = captures[name]
        value = assertion["value"]
        met = actual == value if op == "eq" else actual != value
        return _tier1(met, f"capture {name} {actual} {op} {value}")
    raise ValueError(f"unknown assertion kind: {kind!r}")


# The trail is a sense of place, not an action log, so it records a change
# of PATH and nothing else. `started` is its own field, so capping the
# trail drops old entries without ever losing where the run began.
TRAIL_CAP = 20


def _path_of(url: str) -> str:
    """Pathname only. A filter or a tab must not read as a navigation."""
    raw = str(url or "")
    if "://" not in raw:
        return ""
    rest = raw.split("://", 1)[1]
    cut = rest.find("/")
    if cut < 0:
        return "/"
    path = rest[cut:]
    for mark in ("?", "#"):
        if mark in path:
            path = path.split(mark, 1)[0]
    return path or "/"


def note_place(live: dict, snapshot: dict) -> None:
    """Where we are, and how we got here.

    The loop could already answer "did anything change since last tick" --
    that is what the marker is for -- and could not answer "where am I".
    Those are different questions and only one of them was implemented, so
    an agent standing on the right page spent seven steps trying to reach
    it.

    Run-scoped on purpose: `_advance` clears working memory at every
    milestone boundary, which is why milestone 2 could not know milestone 1
    had already arrived. This is not cleared.
    """
    url = snapshot.get("url")
    if not isinstance(url, str) or not url:
        return
    place = live["place"]
    path = _path_of(url)
    cause = live.pop("place_cause", None) or "redirect"
    place["now"] = {
        "path": path,
        "title": str(snapshot.get("title") or ""),
        "url": url,
    }
    if path != (place["trail"][-1]["path"] if place["trail"] else None):
        place["trail"].append({
            "tick": int(live.get("tick") or 0),
            "path": path,
            "how": cause,
        })
        del place["trail"][:-TRAIL_CAP]
        place["since_move"] = 0
        return
    place["since_move"] = int(place.get("since_move") or 0) + 1


def dead_key(action: dict) -> str:
    role = action["role"]
    label = action["label"].strip().lower()
    rect = action.get("rect")
    if not rect:
        return f"{role}|{label}|0|0"
    x_bucket = int(rect["x"] // 40)
    y_bucket = int(rect["y"] // 40)
    return f"{role}|{label}|{x_bucket}|{y_bucket}"


# Every way an app says "this one is the chosen one". A no-effect click on
# a control already in that state is the expected answer, not evidence the
# control is broken.
_ACTIVE_WORDS = frozenset({"active", "true", "page", "step", "selected",
                           "on", "checked", "open"})
_ACTIVE_KEYS = ("state", "pressed", "current", "selected", "checked")


def already_active(action) -> bool:
    """Measured on a workspace whose four cards are selector tabs. Picking
    the one already picked changes nothing, correctly -- and two of those
    retired it. By the last tick every card the hint named sat in
    dead_controls and the run ended having lost the controls it needed.
    """
    if not isinstance(action, dict):
        return False
    for key in _ACTIVE_KEYS:
        value = action.get(key)
        if isinstance(value, str) and value.strip().lower() in _ACTIVE_WORDS:
            return True
    return False


def note_no_effect(state, key, action) -> None:
    """Queue a control for condemnation -- unless it is already active."""
    if already_active(action):
        return
    state["pending_no_effect"] = key


def commit_pending(state) -> str | None:
    """Returns the control's key the moment it stops being offered.

    The operator could not see this happen: they had a log of seven
    identical clicks and no line anywhere saying the harness had noticed.
    """
    key = state["pending_no_effect"]
    if key is None:
        return None
    count = state["dead_controls"].get(key, 0) + 1
    state["dead_controls"][key] = count
    state["no_effect_streak"] += 1
    state["pending_no_effect"] = None
    return key if count == DEAD_AFTER else None


def discard_pending(state) -> None:
    state["pending_no_effect"] = None
    state["no_effect_streak"] = 0


def note_effect(state, effect: str) -> None:
    if effect not in ("changed", "rejected"):
        return
    state["pending_no_effect"] = None
    state["no_effect_streak"] = 0


def note_fair_look(state, verdict: str) -> None:
    if verdict in ("MET", "NOT_YET"):
        state["fair_look"] = True


def classify_stop(state) -> StopReason | None:
    """Which budget ran out, and say so.

    Four different limits produce two stop words between them, so a run that
    ended after four steps and one that ended after forty both just said
    `navigator_stuck`. The cause is recorded alongside, because "it stopped"
    without "because N actions in a row changed nothing" is not a finding.
    """
    fair = state["fair_look"]
    # Tunable, because 3 is short against a UI where a tab or a disclosure
    # legitimately changes nothing the marker digests.
    streak_limit = int(state.get("no_effect_limit") or 3)
    if state["no_effect_streak"] >= streak_limit:
        state["stop_cause"] = (
            f"{state['no_effect_streak']} actions in a row changed nothing"
        )
        return "unmet" if fair else "navigator_stuck"
    if state["milestone_steps"] >= state["per_milestone_steps"]:
        state["stop_cause"] = (
            f"used all {state['per_milestone_steps']} steps for this milestone"
        )
        return "unmet" if fair else "budget"
    if state["steps"] >= state["max_steps"]:
        state["stop_cause"] = f"used all {state['max_steps']} steps for the run"
        return "unmet" if fair else "budget"
    if state["cannot_tell_streak"] >= 5:
        state["stop_cause"] = (
            f"{state['cannot_tell_streak']} verdicts in a row were CANNOT_TELL"
        )
        return "navigator_stuck"
    return None


# Two returns to the same page state. ONE return is a cancelled dialog:
# open it, read it, cancel, and the page is byte-identical to before.
_CYCLE_LIMIT = 3


def _distress(live) -> str:
    """Why this milestone is stuck THIS TICK, or "" if it is not.

    Equality, not `>=`. `adjudicate` recomputes this every tick from counters
    `replan` is forbidden to reset, so a level test stays true for every
    remaining tick of one stuck episode and fires on all of them. Both
    counters rise by exactly one a tick -- commit_pending is a single `+= 1`,
    _note_marker increments one tally -- and every other writer zeroes them
    outright, so neither can skip its threshold and the crossing fires once.
    A streak that resets and climbs again is a genuinely new episode.

    There is deliberately no "half the steps and nothing moved" signal:
    `milestone_moves == 0` means the marker never differed, which means the
    same fingerprint repeats, which the cycle signal already sees -- and
    sooner than half a step budget.
    """
    limit = max(1, int(live.get("no_effect_limit") or 3) - 1)
    if int(live.get("no_effect_streak") or 0) == limit:
        return f"{limit} actions in a row changed nothing"
    tally = live.get("marker_seen") or {}
    if tally.get(live.get("marker_hash") or "") == _CYCLE_LIMIT:
        return f"the page returned to the same state {_CYCLE_LIMIT} times"
    return ""


# It rides in Jev's `instructions` on every subsequent tick, so a long one
# crowds out the brief.
_HINT_MAX = 200
# A hint claiming the work is done is the cycling scar _PLANNER_SYSTEM
# records: generated guidance that competes with the milestones instead of
# serving them. Measured on aurora-demand-fake-commit, 2026-10-07: the first
# look rewrote "press Approve lens on the Sales Review card" into "the cards
# show Approved; proceed to the Consensus Workbench", the agent obeyed, and
# m2 passed only because it had been true on arrival all along.
_DONE_CLAIMS = (
    "already done", "already met", "already satisfied", "already approved",
    "already complete", "is complete", "has passed", "milestone met",
    "no action", "nothing to do", "no need", "need not", "nothing further",
)
# An instruction opens with a verb. A sentence opening with a determiner is
# describing the page, which is what both hints above did -- and it is the
# one structural tell that separates them from the rewrite in the same run
# that actually helped ("Scroll down in the Consensus Workbench to the
# MENS/WOMENS division rows and click the first 'Commit division' button").
_DESCRIBES = (
    "the ", "a ", "an ", "this ", "these ", "those ", "there ", "it ",
    "both ", "all ",
)


def _refuse_hint(live, secrets, text) -> str:
    """Why this hint must not reach the models, or "" if it may.

    Validation is what keeps the replanner from becoming a junk-injection
    path into every downstream call. It is also the direct guard against the
    scar in _PLANNER_SYSTEM: a generated instruction that competes with the
    milestones instead of serving them.
    """
    if not isinstance(text, str) or not text.strip():
        return "empty"
    said = text.strip()
    if len(said) > _HINT_MAX:
        return f"{len(said)} chars, over {_HINT_MAX}"
    if redact({"hint": said}, secrets)["hint"] != said:
        return "carries a credential"
    low = said.lower()
    for key in live.get("dead_controls") or {}:
        parts = str(key).split("|")
        label = parts[1] if len(parts) > 1 else parts[0]
        if label and label.lower() in low:
            return f"names the dead control {label!r}"
    for claim in _DONE_CLAIMS:
        if claim in low:
            return "claims the milestone is complete"
    if low.startswith(_DESCRIBES):
        return "describes the page instead of naming an action"
    return ""


def _validated_hints(live, spec, reply, mode: str):
    """One validator for all three modes. Returns (accepted, rejections).

    On a first look a refused entry never discards the others: the model
    may be right about m1 and wrong about m4. Distress and boundary steer
    from the cursor, so a rejected cursor refuses every later hint too.
    """
    entries = reply.get("hints")
    if entries is None:
        entries = []
    if not isinstance(entries, list):
        return [], ["hints is not a list"]
    total = len(spec["milestones"])
    # Distress steers the milestone that is stuck. Boundary steers the next
    # one, which is milestone_index after _advance. Later indexes may change
    # with it. Earlier ones will not be read again.
    floor = int(live.get("milestone_index") or 0)
    if mode == "boundary" and floor >= total and entries:
        return [], ["no hint is read after the last milestone"]
    accepted, bad = [], []
    present = set()
    secrets = _actor_secrets(spec)
    for entry in entries:
        if not isinstance(entry, dict):
            bad.append("entry is not an object")
            continue
        at = entry.get("index")
        if not isinstance(at, int) or isinstance(at, bool):
            bad.append("index is not an integer")
            continue
        if not 0 <= at < total:
            bad.append(f"index {at} is not a milestone")
            continue
        if mode in ("boundary", "distress") and at < floor:
            bad.append(f"m{at + 1} has already passed")
            continue
        text = entry.get("hint")
        if text is None:
            # Null is kept: the cursor counts as addressed, and a later
            # hint may ride with it. A rejected entry must not.
            present.add(at)
            continue
        refusal = _refuse_hint(live, secrets, text)
        if refusal:
            bad.append(f"m{at + 1}: {refusal}")
            continue
        why = str(entry.get("why") or "").strip()
        if why and redact({"why": why}, secrets)["why"] != why:
            bad.append(f"m{at + 1}: why carries a credential")
            continue
        present.add(at)
        accepted.append({
            "index": at,
            "text": str(text).strip(),
            "why": why,
        })
    if (
        mode in ("boundary", "distress")
        and floor < total
        and any(at > floor for at in present)
        and floor not in present
    ):
        # The cursor was skipped, or it was present and rejected. Either
        # way the later hints do not get to spend the rescue.
        return [], bad + [f"m{floor + 1} was skipped"]
    return accepted, bad


def _apply_hints(live, spec, accepted, tick: int) -> None:
    """`spec` is never mutated -- it is what the result writer serialises, so
    mutating it would store a test case that is not the one that ran.
    Keeping `original` is what makes a sharpened hint visible rather than
    inferred.
    """
    store = live.setdefault("hint_override", {})
    for entry in accepted:
        at = entry["index"]
        store[at] = {
            "text": entry["text"],
            "why": entry["why"],
            "tick": tick,
            "original": str(spec["milestones"][at].get("hint") or ""),
        }


def _apply_doubt(live, reply, tick: int, *, spec=None):
    """One writer, one store.

    `verdicts` keeps saying exactly what adjudicate decided. That is the
    point and not a side effect: settled_reason derives the run's stop
    reason from `verdict` and `unproven`, so a doubt living inside a verdict
    invites a change where an annotation alters the run's outcome.
    """
    reason = reply.get("assertion_doubt")
    if not isinstance(reason, str) or not reason.strip():
        live.setdefault("assertion_doubt", {})
        return None
    if spec is None:
        return None
    said = reason.strip()
    secrets = _actor_secrets(spec)
    if redact({"reason": said}, secrets)["reason"] != said:
        live.setdefault("assertion_doubt", {})
        return None
    entry = {"reason": said, "tick": tick}
    at = int(live.get("judged_index") or 0)
    live.setdefault("assertion_doubt", {})[at] = entry
    return entry


def _hint_for(live, milestone) -> str:
    """The milestone's instruction, replanned if it has been.

    Both of decide_node's reads must come through here. `live["hint"]` feeds
    the TYPE_TEXT fill prompt; decider_payload's `hint` argument becomes
    `instructions.hint` and is what Jev reads on every tick. Overriding one
    and not the other leaves the model that chooses the OPERATION on the
    sentence the operator wrote before anything had seen the page.
    """
    override = (live.get("hint_override") or {}).get(
        int(live.get("milestone_index") or 0),
    )
    if isinstance(override, dict) and override.get("text"):
        return str(override["text"])
    return str(milestone.get("hint") or "")


# Enough to say "I already did that, last milestone" and not enough to
# distract. append_memory caps at `k`, so these three are pushed out by the
# new milestone's own actions after a few steps -- the context fades exactly
# when it stops being relevant, with no extra machinery.
_CARRY_TICKS = 3


def append_memory(state, entry) -> None:
    state["working_memory"].append({
        "action": entry["action"],
        "effect": entry["effect"],
        "reason": entry["reason"],
    })
    memory = state["working_memory"]
    extra = len(memory) - state["k"]
    if extra > 0:
        del memory[:extra]


def redact(snapshot: dict, secrets: list[str]) -> dict:
    """Scrub every string in the snapshot, not a named list of fields.

    Field-by-field scrubbing leaked: `decider_payload` copies `url` and `title`
    straight into the payload POSTed to the vendor, and `snapshot.js` sets
    `url` from `location.href` -- so an actor's email in a path segment, a
    query string, or an SSO callback token went out unredacted. A generic walk
    means the next field added to snapshot.js cannot reopen the same hole.
    """
    ordered = sorted(
        (secret for secret in secrets if len(secret) >= 4),
        key=len,
        reverse=True,
    )

    def scrub(text: str) -> str:
        for secret in ordered:
            text = text.replace(secret, "[redacted]")
        return text

    def walk(value):
        if isinstance(value, str):
            return scrub(value)
        if isinstance(value, dict):
            return {key: walk(item) for key, item in value.items()}
        if isinstance(value, list):
            return [walk(item) for item in value]
        return value

    return walk(copy.deepcopy(snapshot))


# SCROLL belongs here for the same reason the others do: the decider
# reads `elements`, and an operation with no listed candidates loses
# to one carrying 49 labelled rows however well its criterion reads.
# Being a kind also means the pruning drops it on a page that does
# not scroll, where it was an unanswerable option on every tick.
_OP_KIND = {"CLICK": "click", "TYPE_TEXT": "fill",
            "SELECT": "select", "SCROLL": "scroll"}

# Jev answers multiple choice, so it discriminates on these descriptions --
# they are the only place to say WHEN an operation is right. The System One
# guide is explicit that a rubric must be concrete: "Instead of only saying
# 'judge urgency,' describe the time requirement, customer impact and
# operational consequence for each level." These used to read "Click a
# control". Measured consequences of that: SCROLL offered on fifteen ticks
# and chosen on none; DONE chosen three times in a run that typed nothing;
# TYPE_TEXT never chosen while a field was offered every tick.
_OP_TEXT = {
    "CLICK": (
        "Click a control. For a button, link, tab or row that moves the "
        "task forward. NOT for a field you need to put a value into: "
        "opening a field again does not fill it."
    ),
    "TYPE_TEXT": (
        "Type into a field. Whenever the outcome needs a value entered or "
        "changed. A field that is already open and empty stays empty until "
        "you choose this -- clicking it again will not fill it."
    ),
    "SELECT": (
        "Choose an option. For a dropdown, picker or listbox offering a "
        "fixed set of values, rather than free text."
    ),
    "SCROLL": (
        "Scroll the page. The controls above are ONLY what is in view right "
        "now. `page.hidden` NAMES the controls that are off-screen and says "
        "which way: if the one the goal needs is named there, scrolling is "
        "how you reach it, and no amount of clicking what IS in view will "
        "do instead. Choose this before concluding there is nothing useful "
        "to do."
    ),
    "WAIT": (
        "Wait for the page. Only when something is mid-load or mid-save and "
        "the next control has not appeared yet. Not a way of avoiding a "
        "choice when the page has settled."
    ),
    "PRESS_KEY": (
        "Press a key. For Enter to submit a focused field, Escape to "
        "dismiss, or a key the page itself documents."
    ),
    "BLOCKED": (
        "No useful action. Choose only after scrolling, and only when every "
        "listed control is irrelevant to the goal or already known to be "
        "dead. Prefer this to picking a control you do not believe in."
    ),
    "DONE": (
        "The goal is already done. Choose only when the outcome the goal "
        "names is VISIBLE on the page right now. Having performed the steps "
        "is not the same as seeing the result."
    ),
}

_VERDICTS = {
    "MET": "The assertion holds",
    "NOT_YET": "The assertion does not hold yet",
    "CANNOT_TELL": "The extract is not enough to decide",
}


# Two strikes. One is not enough -- a disclosure can legitimately need a
# second press, and _settled can miss a change it was too quick for.
DEAD_AFTER = 2


def _by_kind(actions, kind: str) -> list:
    return [action for action in actions if action.get("kind") == kind]


def _still_worth_offering(actions, dead_controls) -> list:
    """Take the duds off the menu instead of recommending against them.

    The dead count was passed to the model as state and the dead element was
    handed straight back to it among the choices. On a real run that produced
    seven identical CLICKs on one element, every one no_effect, the page
    marker byte-identical throughout -- six wasted Jev calls and a run that
    ended `unmet` having never tried anything else.

    Never return nothing: an empty menu leaves no move at all, which is
    worse than a dead one.
    """
    if not dead_controls:
        return actions
    kept = []
    for action in actions:
        with contextlib.suppress(Exception):
            if int(dead_controls.get(dead_key(action), 0)) >= DEAD_AFTER:
                continue
        kept.append(action)
    return kept or actions


def _criteria(actions) -> dict:
    criteria = {}
    for action in actions:
        action_id = action.get("id")
        if not isinstance(action_id, str) or not action_id:
            continue
        label = action.get("label")
        if isinstance(label, str) and label:
            criteria[action_id] = label
        else:
            criteria[action_id] = action_id
    if not criteria:
        criteria["none"] = "no compatible control"
    return criteria


def _trimmed_text(snapshot, text_trim) -> str:
    raw_text = snapshot.get("text") or ""
    if not isinstance(raw_text, str):
        raw_text = str(raw_text)
    return raw_text[: int(text_trim)]


def record_payload(run_dir, tick: int, payload: dict, secrets) -> None:
    """Keep what the decider was shown, one JSON object per tick.

    Playwright's trace holds browser operations, not our calls to the
    vendor, and it does not record evaluate return values -- so the snapshot
    appeared in it nowhere. Three separate questions about why the decider
    chose what it chose were answered by reconstructing from counters, and
    the third reconstruction was wrong.

    Redacted like every other thing that leaves the loop: the page text is
    whatever the app rendered, and the lab's rule is that nothing writes a
    credential down. Never raises -- a diagnostic that can end a run is
    worse than no diagnostic.
    """
    if run_dir is None:
        return
    try:
        body = redact({"tick": int(tick), **payload}, tuple(secrets or ()))
        line = json.dumps(body, default=str)
        path = Path(run_dir) / "payloads.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except Exception as err:
        _LOG.debug("payload record skipped: %s", type(err).__name__)


def decider_payload(
    snapshot, goal, brief, hint, memory, dead_controls, text_trim, place=None,
):
    actions = snapshot.get("actions") or []
    page = {"text": _trimmed_text(snapshot, text_trim)}
    for key in ("url", "title"):
        if key in snapshot:
            page[key] = snapshot[key]
    # snapshot.js skips any element whose centre is outside the viewport, so
    # the element list describes the fold, not the page. Without this the
    # decider had no evidence that scrolling would reveal anything, and
    # chose SCROLL on none of fifteen ticks where it was offered.
    # Named, so scrolling stops being a guess. A count of pixels says the
    # page is long; a list saying "Commit, below" says where the thing the
    # goal names actually is.
    hidden = snapshot.get("hidden")
    if isinstance(hidden, dict) and hidden.get("count"):
        page["hidden"] = hidden
    scroll = snapshot.get("scroll")
    if isinstance(scroll, dict):
        viewport = int(snapshot.get("h") or 0)
        at = int(scroll.get("y") or 0)
        tall = int(scroll.get("height") or 0)
        page["scroll"] = {
            "y": at,
            "page_height": tall,
            "viewport_height": viewport,
            "below": max(0, tall - viewport - at),
        }
    elements = {
        op: _still_worth_offering(_by_kind(actions, kind), dead_controls)
        for op, kind in _OP_KIND.items()
    }
    instructions = {"goal": goal, "brief": brief, "hint": hint}
    # Only offer what can be carried out. _criteria inserts a `none`
    # sentinel for an empty target list, so an impossible pick is legal
    # rather than fatal -- act returns missing_target at rung 0 and the tick
    # is spent. Three of seventeen went that way in one measured run, and
    # every unanswerable option is noise the decider reasons past on every
    # step. SCROLL, WAIT and PRESS_KEY need no element; BLOCKED and DONE are
    # how it says it cannot or need not act, so those always stay.
    offered_ops = {
        op: text for op, text in _OP_TEXT.items()
        if op not in _OP_KIND or elements[op]
    }
    questions = {
        "operation": {
            "type": "choice",
            "instructions": {
                "goal": goal,
                "brief": brief,
                "hint": hint,
                "question": "Which operation comes next?",
            },
            "criteria": offered_ops,
        },
    }
    for op, kind in _OP_KIND.items():
        questions[f"{op.lower()}_target"] = {
            "type": "choice",
            "instructions": {
                "goal": goal,
                "question": f"Which element for {op}?",
            },
            "criteria": _criteria(elements[op]),
        }
    state = {
        "page": page,
        "elements": elements,
        "recent_actions": memory,
        "dead_controls": dead_controls,
        "instructions": instructions,
    }
    if place:
        # The decider could see url and title buried in `page` and nothing
        # ever made anything of them. Named, with a dwell count, "open the
        # page you are standing on" stops looking like a reasonable move.
        state["place"] = place
    return {"state": state, "questions": questions}


_BRIEF_LABEL = re.compile(r"^\s*\**([A-Z][A-Z ]{2,}?)\**\s*:")


def avoid_lines(brief, cap: int = 600) -> str:
    """The AVOID part of the route brief, which is where the app's own words
    about mock surfaces end up.

    No code can detect a mock panel: one app ships a ribbon, the next a Demo
    pill, the next a footnote, the next nothing at all. So the UI notes state
    the convention, the planner folds it into AVOID, and this forwards it.

    Only AVOID travels. The brief runs to 25 lines, the judge needs one part
    of it, and that part is the one carrying the declaration.
    """
    taking = False
    held = []
    for line in str(brief or "").splitlines():
        found = _BRIEF_LABEL.match(line)
        if found:
            taking = found.group(1).strip() == "AVOID"
            if taking:
                held.append(line[found.end():].strip())
            continue
        if taking and line.strip():
            held.append(line.strip())
    return "\n".join(one for one in held if one)[:cap]


def adjudicator_payload(
    extract: str, assertion: dict, streak: int, place=None, avoid: str = "",
) -> dict:
    state = {"extract": extract, "assertion": assertion, "streak": streak}
    said = "Does the extract show the assertion is met?"
    if place:
        state["place"] = place
        said = (
            "Does the extract show the assertion is met? `place` names the "
            "page this extract was taken from and how the run reached it; "
            "judge the extract, and use `place` only to read it in context."
        )
    if avoid:
        # The app states its own convention in the notes; this only repeats
        # it. A judge without this passes a milestone on a mock panel's
        # plausible numbers, which is how a run reports a write that never
        # happened.
        state["avoid"] = avoid
        said += (
            " `avoid` repeats what this app's own notes say is mock, "
            "unwired, dead or read-only, in whatever words that app uses. "
            "If the extract comes from one of those surfaces, the assertion "
            "is NOT met: synthetic data is not evidence that anything was "
            "written."
        )
    return {
        "state": state,
        "questions": {
            "operation": {
                "type": "choice",
                "instructions": said,
                "criteria": dict(_VERDICTS),
            },
        },
    }


_JEV_OPS = frozenset({
    "CLICK", "TYPE_TEXT", "SELECT", "SCROLL", "WAIT", "PRESS_KEY",
})


def _lookup_action(snapshot, target):
    for action in snapshot.get("actions") or []:
        if action.get("id") == target:
            return action
    return None


def _operation(decision, action) -> str:
    # Snapshot kind is the jev-ultrafast word. Decision operation is the Jev word.
    kind_op = {
        "fill": "TYPE_TEXT",
        "click": "CLICK",
        "select": "SELECT",
        "scroll": "SCROLL",
        "wait": "WAIT",
    }
    named = decision.get("operation")
    if named in _JEV_OPS:
        return named
    return kind_op.get(action.get("kind"), "CLICK")


def _overlaps(box, rect) -> bool:
    if not box or not rect:
        return False
    left = rect["x"] - 40
    top = rect["y"] - 40
    right = rect["x"] + rect["w"] + 40
    bottom = rect["y"] + rect["h"] + 40
    return (
        box["x"] < right
        and box["x"] + box["width"] > left
        and box["y"] < bottom
        and box["y"] + box["height"] > top
    )


def _centre_distance(box, rect) -> float:
    bx = box["x"] + box["width"] / 2
    by = box["y"] + box["height"] / 2
    rx = rect["x"] + rect["w"] / 2
    ry = rect["y"] + rect["h"] / 2
    return (bx - rx) ** 2 + (by - ry) ** 2


async def _closest(locator, count, rect):
    best = locator.nth(0)
    best_dist = None
    for index in range(count):
        candidate = locator.nth(index)
        box = await candidate.bounding_box()
        if box is None or not rect:
            continue
        dist = _centre_distance(box, rect)
        if best_dist is None or dist < best_dist:
            best = candidate
            best_dist = dist
    return best


def _control_label(action) -> str:
    label = str(action.get("label") or "")
    if action.get("kind") == "select" and " → " in label:
        return label.split(" → ", 1)[0].strip()
    return label


async def _resolve(page, action):
    role = action.get("role")
    label = _control_label(action)
    rect = action.get("rect")
    if not role:
        return 4, None, False
    # snapshot.js labels a control with its ROLE when it has no accessible
    # name -- `label: name(e) || rname`. A grid cell editor usually has
    # none, so the action arrives labelled "textbox", and asking for a
    # control NAMED "textbox" finds nothing and strands it on rung 4. When
    # the label IS the role, there is no name to match on: resolve by role
    # and geometry, which is what rung 2 is for.
    unnamed = not label.strip() or label.strip() == role
    if unnamed:
        locator = page.get_by_role(role)
    else:
        locator = page.get_by_role(role, name=label)
    count = await locator.count()
    if count == 0:
        return 4, None, False
    if count == 1 and not unnamed:
        rung = 1
        chosen = locator
    else:
        rung = 2
        chosen = await _closest(locator, count, rect)
    box = await chosen.bounding_box()
    if not _overlaps(box, rect):
        return 3, None, True
    return rung, chosen, False


def _squash(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", str(text).strip().lower()).strip()


def _bound(bindings: dict, label: str) -> str | None:
    """Find the operator's value for a field, without needing the exact label.

    This was a plain dict lookup on the lowercased label, and real labels
    carry units, casing, asterisks and parentheses nobody predicts -- so a
    milestone asserting "137" could sail straight past a field labelled
    "Recommended Quantity (units)", let the text model invent a number
    instead, and then fail an assertion the run had never had a chance of
    meeting. Matching is on alphanumerics only, either way round, and the
    LONGEST binding wins so a more specific one is never shadowed.

    A "*" binding is the escape hatch: use it when the run must type the
    same value whatever the field turns out to be called.
    """
    wanted = _squash(label)
    if not wanted:
        return None
    best: tuple[int, str] | None = None
    for name, value in bindings.items():
        candidate = _squash(name)
        if not candidate or candidate == "*":
            continue
        if candidate == wanted or candidate in wanted or wanted in candidate:
            if best is None or len(candidate) > best[0]:
                best = (len(candidate), str(value))
    if best is not None:
        return best[1]
    if "*" in bindings:
        return str(bindings["*"])
    return None


_FILL_SYSTEM = (
    "You write the value that goes in one form field. Return JSON whose "
    '"text" field holds that value and nothing else. Keep it short and '
    "plausible for the field. Follow the test data when it names a value. "
    "If the field already holds something, your value MUST differ from it "
    "-- an edit that reproduces the current value has edited nothing."
)


async def _fill_value(
    action, bindings, text_client, snapshot, live=None,
) -> tuple[str, str]:
    """Jev picks the control. The text model picks what goes in it.

    Jev is a decision model: it chooses among options, it does not write
    text. So a TYPE_TEXT needs a second source, and this is it -- the only
    place in the loop that generates rather than selects.

    It is the DEFAULT, not the fallback. Bindings came first for a while,
    and they are keyed by the field's accessible LABEL, which means the
    operator has to already know what the app calls its fields -- the one
    thing a harness pointed at an unseen app cannot assume. They survive as
    an override for a run that must type one exact string; everything else
    goes through here.

    It gets the goal, the route brief, the milestone hint, the scenario's
    test data in plain language, and -- for an edit -- the value the field
    ALREADY HOLDS, because a value that reproduces the current one has
    edited nothing.
    """
    bound = _bound(bindings, str(action.get("label") or ""))
    if bound is not None:
        return bound, "binding"
    key = str(action.get("label") or "").strip().lower()
    text = snapshot.get("text")
    page = text if isinstance(text, str) else ""
    lines = [f"Field: {key}"]
    held = action.get("value")
    if isinstance(held, str) and held.strip():
        lines.append(f"The field currently holds: {held}")
        lines.append("Your value must differ from it.")
    for label, name in (
        ("Goal", "goal"),
        ("Plan", "brief"),
        ("Now", "hint"),
        ("Test data", "test_data"),
    ):
        said = (live or {}).get(name)
        if isinstance(said, str) and said:
            lines.append(f"{label}: {said}")
    lines.append(f"Page:\n{page}")
    user = "\n".join(lines)
    typed = await asyncio.to_thread(text_client.complete, _FILL_SYSTEM, user)
    _note_slm(live, user)
    return str(typed), "slm"


def _note_slm(live, sent: str) -> None:
    """The one generative call in the loop, and it was counted nowhere.

    Its egress was missing from text_bytes too, so the number the lab exists
    to produce under-reported every run that typed anything.
    """
    if live is None:
        return
    live["slm_calls"] = int(live.get("slm_calls") or 0) + 1
    live["text_bytes"] = int(live.get("text_bytes") or 0) + len(sent)


def _action_key(action) -> str:
    if action.get("role"):
        return dead_key(action)
    label = str(action.get("label") or "").strip().lower()
    kind = action.get("kind") or "action"
    return f"{kind}|{label}|0|0"


def _outcome(effect, reason, rung, action, operation: str) -> dict:
    if action is None:
        key = f"{operation.lower()}||0|0"
    else:
        key = _action_key(action)
    return {
        "effect": effect,
        "reason": reason,
        "rung": rung,
        "action_key": key,
    }


async def _click_centre(page, rect) -> None:
    box = rect or {"x": 0, "y": 0, "w": 0, "h": 0}
    await page.mouse.click(box["x"] + box["w"] / 2, box["y"] + box["h"] / 2)


async def _select_at_point(page, rect, value) -> None:
    if not rect or value is None:
        return
    point = [rect["x"] + rect["w"] / 2, rect["y"] + rect["h"] / 2]
    handle = await page.evaluate_handle(
        "([x, y]) => document.elementFromPoint(x, y)",
        point,
    )
    try:
        tag = await handle.evaluate("el => (el && el.tagName) || ''")
        if tag == "SELECT":
            await handle.select_option(str(value))
    finally:
        await handle.dispose()


async def _type_at_point(page, value) -> None:
    """Rung 4 clicked the field and returned, with no TYPE_TEXT branch at all.

    On a field that is a replacement rather than an append -- a quantity, a
    price -- a click opens the editor and leaves it holding what it always
    held, which from the outside looks exactly like "the agent found the
    edit window and could not change the text". Select-all first, because
    the click only places a caret.
    """
    await page.keyboard.press("ControlOrMeta+a")
    await page.keyboard.press("Delete")
    await page.keyboard.type(str(value))


async def _execute(page, locator, rung, operation, action, decision, value):
    if operation == "WAIT":
        return
    if operation == "SCROLL":
        # The action carries its own delta -- +560 down, -560 up. This read
        # `decision`, which never has one, so every scroll went DOWN by the
        # default and scroll_up could not have worked.
        delta = (action or {}).get("delta")
        if delta is None:
            delta = decision.get("delta")
        if delta is None:
            delta = 560
        await page.mouse.wheel(0, delta)
        return
    if operation == "PRESS_KEY":
        await page.keyboard.press(decision["key"])
        return
    if rung == 4 or locator is None:
        rect = action.get("rect") if action else None
        await _click_centre(page, rect)
        if operation == "SELECT":
            await _select_at_point(page, rect, value)
        elif operation == "TYPE_TEXT":
            await _type_at_point(page, value)
        return
    if operation == "CLICK":
        await locator.click()
    elif operation == "TYPE_TEXT":
        await locator.fill(value)
    elif operation == "SELECT":
        await locator.select_option(value)


async def _alert_texts(page) -> list[str]:
    alerts = page.get_by_role("alert")
    count = await alerts.count()
    texts = []
    for index in range(count):
        raw = await alerts.nth(index).inner_text()
        texts.append(raw.strip())
    return texts


def _changed_alerts(before: list[str], after: list[str]) -> list[str]:
    pool = list(before)
    changed = []
    for text in after:
        if text in pool:
            pool.remove(text)
            continue
        changed.append(text)
    return changed


# Visible only: a permanently-mounted hidden spinner would otherwise hold
# every settle open until the budget expires.
_BUSY = (
    '[aria-busy="true"]:visible, [role="progressbar"]:visible, '
    '[aria-live="polite"][data-loading="true"]:visible'
)
_QUIET_MS = 250
_SETTLE_MS = 4000
# A stream, a long poll or an SSE channel never finishes, and counting one as
# in-flight would make every settle burn its whole budget.
_STREAM_MS = 5000


def _began(live, request) -> None:
    if live is None or request.resource_type not in _ACTION_RESOURCES:
        return
    live.setdefault("inflight", {})[request] = time.monotonic()


def _ended(live, request) -> None:
    if live is None:
        return
    live.setdefault("inflight", {}).pop(request, None)


def _in_flight(live) -> int:
    if live is None:
        return 0
    pending = live.get("inflight") or {}
    now = time.monotonic()
    return sum(
        1 for started in pending.values()
        if (now - started) * 1000 < _STREAM_MS
    )


async def _busy(page, live) -> bool:
    if _in_flight(live):
        return True
    with contextlib.suppress(Exception):
        return bool(await page.locator(_BUSY).count())
    return False


async def _await_quiet(page, cdp, live=None, budget_ms=_SETTLE_MS) -> dict:
    """Return a snapshot of a page that has stopped moving.

    This used to return the instant the marker FIRST changed, capped at
    500ms. For a save that is the spinner appearing, tens of milliseconds
    in -- so the loop went on to adjudicate the loading state. Measured
    against an app with an optimistic UI, the row it had just added was
    still on screen, the write was still in flight, the milestone read MET,
    and the run reported a save that the server went on to reject.

    Quiet means three things at once: nothing in flight that this page
    started, no visible busy indicator, and a marker that has held still for
    _QUIET_MS. Bounded, because some pages never go quiet.
    """
    deadline = time.monotonic() + budget_ms / 1000
    snapshot = await observe(page, cdp)
    steady = time.monotonic()
    while time.monotonic() < deadline:
        # No snapshot while it is busy: snapshot.js walks the whole DOM, and
        # the busy check is one selector count. The waiting happens here, so
        # this is where the cost would have been.
        if await _busy(page, live):
            steady = time.monotonic()
            await asyncio.sleep(0.05)
            continue
        fresh = await observe(page, cdp)
        if fresh.get("marker") != snapshot.get("marker"):
            steady = time.monotonic()
        snapshot = fresh
        if (time.monotonic() - steady) * 1000 >= _QUIET_MS:
            return snapshot
        await asyncio.sleep(0.05)
    return snapshot


def _budget_ms(live) -> int:
    if live is None:
        return _SETTLE_MS
    return int(live.get("settle_ms") or _SETTLE_MS)


async def _settled(page, cdp, before, live=None, budget_ms=_SETTLE_MS) -> bool:
    fresh = await _await_quiet(page, cdp, live, budget_ms)
    return fresh.get("marker") != before


_ACTION_RESOURCES = frozenset({"document", "fetch", "xhr"})
_TARGETLESS = frozenset({"SCROLL", "WAIT", "PRESS_KEY"})


def _hear_factory(statuses: list):
    def _hear(response) -> None:
        status = response.status
        if status < 400 or status > 499:
            return
        kind = response.request.resource_type
        if kind not in _ACTION_RESOURCES:
            return
        statuses.append(status)

    return _hear


def _rejection_reason(changed: list[str], statuses: list[int]) -> str:
    text = next((item for item in changed if item), "")
    if text:
        return text
    if statuses:
        return str(statuses[0])
    return ""


async def act(
    page, snapshot, decision, bindings, text_client, live=None,
) -> dict:
    named = decision.get("operation")
    if named in _TARGETLESS:
        action = None
        operation = named
    else:
        action = _lookup_action(snapshot, decision.get("target"))
        if action is None:
            return {
                "effect": "no_effect",
                "reason": "missing_target",
                "rung": 0,
                "action_key": "",
            }
        operation = _operation(decision, action)
    rung = 1
    locator = None
    if operation in ("CLICK", "TYPE_TEXT", "SELECT"):
        rung, locator, mismatch = await _resolve(page, action)
        if mismatch:
            return _outcome(
                "no_effect", "rect_mismatch", rung, action, operation,
            )
    value = None
    source = ""
    if operation == "TYPE_TEXT":
        value, source = await _fill_value(
            action, bindings or {}, text_client, snapshot, live,
        )
        _remember_typed(live, value)
    elif operation == "SELECT":
        value = action.get("value")
        source = "option"
    statuses: list[int] = []
    hear = _hear_factory(statuses)
    before_alerts = await _alert_texts(page)
    page.on("response", hear)
    cdp = None
    try:
        cdp = await page.context.new_cdp_session(page)
        await _execute(
            page, locator, rung, operation, action, decision, value,
        )
        moved = await _settled(
            page, cdp, snapshot.get("marker"), live, _budget_ms(live),
        )
        after_alerts = await _alert_texts(page)
    finally:
        page.remove_listener("response", hear)
        if cdp is not None:
            await cdp.detach()
    changed = _changed_alerts(before_alerts, after_alerts)
    if changed:
        reason = _rejection_reason(changed, statuses)
        effect, said = "rejected", reason
    elif statuses:
        effect, said = "rejected", str(statuses[0])
    elif not moved:
        effect, said = "no_effect", None
    else:
        effect, said = "changed", None
    return _typed_into(
        _outcome(effect, said, rung, action, operation), value, source,
    )


def _remember_typed(live, value) -> None:
    """What the milestone will check, so the operator need not know it."""
    if live is None or value is None or not str(value).strip():
        return
    live.setdefault("typed", []).append(str(value))


def _typed_into(outcome: dict, value, source: str) -> dict:
    """What was typed, and who decided it.

    Reporting only the effect made the most consequential part of an editing
    scenario invisible: the value IS what the milestone tests, and whether
    it came from a binding or was invented by the text model is the
    difference between a controlled run and a guess.
    """
    if value is None:
        return outcome
    outcome["value"] = str(value)
    outcome["source"] = source
    return outcome


def _actors_for_gate(spec: dict) -> list[str]:
    known = spec["actors"]
    chosen: list[str] = []
    primary = spec.get("actor")
    if primary in known:
        chosen.append(primary)
    for milestone in spec.get("milestones") or []:
        for verb in milestone.get("before") or []:
            if verb.get("verb") != "switch_actor":
                continue
            name = verb.get("actor")
            if name in known and name not in chosen:
                chosen.append(name)
    return chosen


def _watch_auth(page) -> list[str]:
    """Record what the sign-in request actually answered.

    A button stuck on "Signing in…" looks identical whether the call is slow,
    hung, or came back 401 with the error rendered as plain markup. The status
    line is what tells them apart.
    """
    seen: list[str] = []

    def hear(response) -> None:
        with contextlib.suppress(Exception):
            kind = response.request.resource_type
            if kind not in ("xhr", "fetch", "document"):
                return
            if response.status < 300:
                return
            seen.append(f"{response.status} {response.url[:120]}")

    def broke(request) -> None:
        with contextlib.suppress(Exception):
            seen.append(f"FAILED {request.url[:120]} -- {request.failure}")

    page.on("response", hear)
    page.on("requestfailed", broke)
    return seen


def _was_rejected(auth: list[str]) -> bool:
    return any(
        line.split(" ", 1)[0].isdigit()
        and int(line.split(" ", 1)[0]) in _REJECTED
        for line in auth
    )


async def _await_signed_in(page, timeout_ms: int, auth: list[str]) -> None:
    """Give an async login time to land before judging it.

    A real sign-in is a round trip plus a client-side route change; checking
    the password count on the line after click() always still sees the form.
    The corpus does a synchronous form POST, so it had already navigated by
    then -- which is exactly why the tests passed and a real app did not.
    """
    started = time.monotonic()
    entry_url = page.url
    deadline = started + (timeout_ms / 1000)
    # Watch for EITHER signal. Waiting only on the password field misses an app
    # that routes away and unmounts the form, and waiting only on the URL
    # misses one that swaps the panel in place.
    while time.monotonic() < deadline:
        with contextlib.suppress(Exception):
            if not await page.locator(_PASSWORD_FIELD).count():
                return
            if page.url != entry_url and "login" not in page.url.lower():
                return
        # The API answered and said no. Waiting out a 60s ceiling built for a
        # cold backend would turn a wrong password into a one-minute stall.
        if _was_rejected(auth):
            return
        await asyncio.sleep(0.25)


async def _gate_result(
    page, timeout_ms: int, clicked: str, auth: list[str],
) -> tuple[str | None, str]:
    started = time.monotonic()
    await _await_signed_in(page, timeout_ms, auth)
    waited_ms = int((time.monotonic() - started) * 1000)
    alerts = await _alert_texts(page)
    left = await page.locator(_PASSWORD_FIELD).count()
    if left == 0:
        return None, ""
    # NOT navigator_stuck: there is no navigator in the gate, so that reason
    # was a category error. A sign-in that did not complete is `credentials`
    # per the blocker taxonomy. Carry the evidence -- a bare reason leaves the
    # operator guessing between wrong password, wrong field and wrong path.
    said = "; ".join(text for text in alerts if text)[:300]
    detail = (
        f"clicked {clicked!r}, waited {waited_ms}ms, still a password field at "
        f"{page.url}"
    )
    if auth:
        # Decisive: a 401 means the credentials, a 5xx means their API, and
        # nothing here after a full wait means the request never answered.
        detail = f"{detail} — auth responses: {'; '.join(auth[:3])}"
    elif waited_ms >= timeout_ms - 500:
        detail = f"{detail} — no failing response; the sign-in never answered"
    if said:
        detail = f"{detail} — page said: {said}"
    else:
        # No role=alert anywhere. Most apps render errors as plain markup, so
        # quote what is actually on screen rather than reporting silence.
        with contextlib.suppress(Exception):
            body = (await page.locator("body").inner_text()).strip()
            body = " ".join(body.split())[:300]
            if body:
                detail = f"{detail} — page text: {body}"
    return "credentials", detail


async def prepare(
    page,
    context,
    verb: dict,
    storage_by_actor: dict,
    holder: dict,
    decider=None,
) -> None:
    kind = verb.get("verb")
    if kind == "reload":
        await page.reload()
        return
    if kind != "switch_actor":
        return
    state = storage_by_actor[verb["actor"]]
    fresh = await context.browser.new_context(storage_state=state)
    await fresh.tracing.start(screenshots=True, snapshots=True)
    holder["switched"] = fresh
    opened = await fresh.new_page()
    arm = holder.get("arm")
    if arm is not None:
        arm(opened)
    await opened.goto(page.url)
    holder["page"] = opened


_LOGIN_PATH = "/clean/login"
_EMAIL_FIELD = (
    "input[type=email], input[name=email], input[name=username], "
    "input[name=user], input[autocomplete=username]"
)
_SUBMIT_NAME = re.compile(r"sign in|log ?in|submit|continue", re.I)
# "Continue with Google" matches _SUBMIT_NAME and usually sits ABOVE the form,
# so taking the first match clicked federated login, nothing happened to the
# password form, and the gate reported a failure with no error on the page.
_FEDERATED = re.compile(
    r"google|microsoft|apple|github|facebook|okta|auth0|saml|sso|"
    r"single sign|azure ad|entra",
    re.I,
)
# Measured against a scale-to-zero Azure Container App: a COLD auth API left
# the login POST unanswered for over 30s, with no response and no error, so
# any shorter budget reports a working sign-in as bad credentials. The cost of
# a generous ceiling is bounded by the early exit in _await_signed_in, which
# returns the moment the API actually rejects us.
_GATE_TIMEOUT_MS = 60000
_REJECTED = (400, 401, 403, 422)


def _gate_ms(spec) -> int:
    return int(spec.get("gate_timeout_ms") or _GATE_TIMEOUT_MS)


async def _first_visible(page, selector: str):
    """Resolve a field without authoring a selector against an unknown UI."""
    candidates = page.locator(selector)
    for index in range(await candidates.count()):
        one = candidates.nth(index)
        if await one.is_visible():
            return one
    return None


async def _label_of(one) -> str:
    with contextlib.suppress(Exception):
        text = (await one.inner_text()).strip()
        if text:
            return text
    with contextlib.suppress(Exception):
        value = await one.get_attribute("value")
        if value:
            return value.strip()
    return "submit"


async def _button_names(page) -> list[str]:
    """What the gate could see, for the failure detail."""
    buttons = page.get_by_role("button")
    names: list[str] = []
    with contextlib.suppress(Exception):
        total = min(await buttons.count(), 12)
        for index in range(total):
            label = await _label_of(buttons.nth(index))
            if label and label not in names:
                names.append(label)
    return names


async def _submit_login(page, timeout_ms: int) -> tuple[str | None, list[str]]:
    """Click the submit belonging to the PASSWORD FIELD'S OWN form.

    Scoping to that form is what keeps a federated button from winning; the
    name match is only the fallback, and it skips federated providers.
    """
    seen = await _button_names(page)
    scopes = []
    owner = page.locator("form").filter(has=page.locator(_PASSWORD_FIELD))
    if await owner.count():
        scopes.append(owner.first)
    scopes.append(page)
    for scope in scopes:
        explicit = scope.locator("button[type=submit], input[type=submit]")
        if await explicit.count():
            target = explicit.first
            label = await _label_of(target)
            await target.click(timeout=timeout_ms)
            return label, seen
        named = scope.get_by_role("button", name=_SUBMIT_NAME)
        for index in range(await named.count()):
            one = named.nth(index)
            label = await _label_of(one)
            if _FEDERATED.search(label):
                continue
            await one.click(timeout=timeout_ms)
            return label, seen
    return None, seen


def _gate_step(on_step, step: str, detail: str = "") -> None:
    if on_step is None:
        return
    on_step(step, detail)


_GATE_STEPS = 8
# A short wait between the agent's steps, so a submit that takes a moment is
# not read as a dead end. The FULL budget is spent once, after the loop.
_GATE_SETTLE_MS = 3000
_EMAILISH = re.compile(
    r"e-?mail|user ?name|user ?id|log ?in|account|identifier|sign ?in as",
    re.I,
)
_GATE_GOAL = (
    "Sign in to this application. Fill in the identifier or email field if "
    "one is empty, then activate the control that submits the sign-in, "
    "following any intermediate step the page presents. Do not register a "
    "new account and do not use a third-party sign-in provider."
)


async def _prefill(page, creds) -> None:
    """Type the credentials Playwright can find, without telling the model.

    snapshot.js drops `type=password` on purpose, so the decider never sees a
    password field and cannot target one -- which is exactly the property we
    want, and also the reason the agent cannot complete a login on its own.
    The harness fills those fields directly instead. Filling is idempotent:
    a field that already holds something is left alone, so re-running this
    each step cannot clobber what the agent just typed.
    """
    for selector, key in (
        (_EMAIL_FIELD, "email"),
        (_PASSWORD_FIELD, "password"),
    ):
        one = await _first_visible(page, selector)
        if one is None:
            continue
        with contextlib.suppress(Exception):
            if (await one.input_value()).strip():
                continue
            await one.fill(creds[key])


def _gate_bindings(snapshot, creds) -> dict:
    """Let the model fill an identifier field we did not recognise.

    Keyed by label, because that is how _fill_value resolves a value. The
    password is never in here and never needs to be: it has no snapshot
    action to bind to, by construction.
    """
    bound: dict = {}
    for action in snapshot.get("actions") or []:
        if action.get("kind") != "fill":
            continue
        label = str(action.get("label") or "").strip()
        if label and _EMAILISH.search(label):
            bound[label.lower()] = creds["email"]
    return bound


def _gate_refusal(outcome, auth: list[str], mark: int) -> str:
    """What the app said NO to, scoped to the action that just ran.

    Scoping matters both ways. A sticky "was ever refused" latch would fail a
    login whose first probe 401s and whose second succeeds. And ignoring
    refusals entirely would call an error page success: it has no password
    field either, which is the only other thing we look at.
    """
    fresh = [line for line in auth[mark:] if _was_rejected([line])]
    if fresh:
        return "; ".join(fresh[:3])
    if outcome is not None and outcome.get("effect") == "rejected":
        return str(outcome.get("reason") or "refused")
    return ""


async def _gate_done(page, latch: dict) -> bool:
    """Signed in means a password field was here and then went away.

    Absence alone is not enough -- step one of a two-step login has no
    password field either, and calling that success would hand back an
    unauthenticated storage state that fails much later and much less
    legibly.
    """
    if await page.locator(_PASSWORD_FIELD).count():
        latch["seen"] = True
        return False
    return bool(latch["seen"])


def _gate_note(decision, snapshot, outcome) -> str:
    action = _lookup_action(snapshot, decision.get("target")) or {}
    label = str(action.get("label") or "")[:40]
    operation = decision.get("operation") or "?"
    return f"{operation} {label} -- {outcome['effect']}".strip()


async def _gate_missing(page) -> str:
    """Name the part of the login the deterministic path cannot see."""
    if await _first_visible(page, _EMAIL_FIELD) is None:
        return "email field"
    if await _first_visible(page, _PASSWORD_FIELD) is None:
        return "password field"
    return ""


async def _gate_agent(page, spec, name, clients, on_step, timeout_ms):
    """Drive the login with the same loop that drives everything else.

    The deterministic path handles the common shape and reports one clear
    failure when the credentials are wrong. It cannot handle an unusual one:
    a login behind a link, an identifier field with an unguessable name, a
    two-step form. Rather than widen the selector list for ever, hand those
    to the agent -- but keep the parts that must not be guessed (which
    credential goes where, when we are actually signed in) deterministic.
    """
    creds = spec["actors"][name]
    secrets = _actor_secrets(spec)
    trim = int(spec.get("text_trim") or 6000)
    steps = max(1, int(spec.get("gate_steps") or _GATE_STEPS))
    latch: dict = {"seen": False}
    memory: list = []
    auth = _watch_auth(page)
    taken = 0
    refused = ""
    for _step in range(steps):
        await _prefill(page, creds)
        if refused:
            return "credentials", (
                f"actor {name}: the app refused the sign-in — {refused}"
            ), taken
        if await _gate_done(page, latch):
            break
        cdp = await page.context.new_cdp_session(page)
        try:
            raw = await observe(page, cdp)
        finally:
            await cdp.detach()
        snapshot = redact(raw, secrets)
        payload = decider_payload(
            snapshot, _GATE_GOAL, "", "", memory, [], trim,
        )
        decision = await asyncio.to_thread(clients["decider"].choose, payload)
        if decision.get("operation") in _NON_ACTIONS:
            break
        mark = len(auth)
        outcome = await act(
            page,
            snapshot,
            decision,
            _gate_bindings(snapshot, creds),
            clients["text"],
        )
        taken += 1
        note = _gate_note(decision, snapshot, outcome)
        memory.append({"action": note, "effect": outcome["effect"]})
        _gate_step(on_step, "agent", note)
        if latch["seen"]:
            # A submit has probably just gone out. Give it a moment, but not
            # the cold-backend budget -- that is spent once, below.
            await _await_signed_in(page, _GATE_SETTLE_MS, auth)
        refused = _gate_refusal(outcome, auth, mark)
    await _prefill(page, creds)
    if not refused and not await _gate_done(page, latch):
        # Last chance, with the full budget: if the agent did submit, a cold
        # backend is the one thing that would still have it looking unfinished.
        mark = len(auth)
        await _await_signed_in(page, timeout_ms, auth)
        refused = _gate_refusal(None, auth, mark)
    if not refused and await _gate_done(page, latch):
        _gate_step(on_step, "signed_in", f"as {name}, agent took {taken} steps")
        return None, "", taken
    detail = (
        f"actor {name}: the agent took {taken} of {steps} steps at {page.url} "
        f"and never got past a sign-in"
    )
    if refused:
        detail = f"{detail} — the app refused it: {refused}"
    elif not latch["seen"]:
        detail = f"{detail} — it never found a password field"
    return "credentials", detail, taken


async def login_gate(
    browser, spec, base, frames=None, on_step=None, clients=None,
    notes=None,
) -> tuple[dict, str | None, str]:
    """Sign in, and record what that cost.

    Measured, not guessed: 84s elapsed before the first frame of a run whose
    ticks then cost 1.4s each, and nothing stored said whether that was the
    network or an escalation burning steps. Caching the session would have
    hidden the reason rather than fixed it.

    `notes` is an optional sink, so the ten existing callers keep unpacking a
    three-tuple. Rows are filled even when the gate fails -- a failed sign-in
    is exactly when the path it took matters.
    """
    rows: list[dict] = []
    started = time.monotonic()
    try:
        return await _drive_gate(
            browser, spec, base, frames, on_step, clients, rows,
        )
    finally:
        if isinstance(notes, dict):
            notes["gate"] = {
                "total_ms": int((time.monotonic() - started) * 1000),
                "actors": rows,
            }


async def _drive_gate(
    browser, spec, base, frames, on_step, clients, rows,
) -> tuple[dict, str | None, str]:
    """Log each actor in once, at a path the SPEC names.

    This used to hardcode the corpus: `base + "/clean/login"`, `input[name=
    email]` and a button literally called "Sign in". Pointed at any real app it
    navigated to a 404 and then sat for Playwright's full 30s default waiting
    for a field that could never appear -- which reads as a hang, not a
    misconfiguration. Path comes from the spec; the fields are resolved the way
    the rest of the design resolves things, by role and type rather than by a
    selector authored against a UI we have not seen.
    """
    login_path = str(spec.get("login_path") or _LOGIN_PATH)
    if not login_path.startswith("/"):
        login_path = "/" + login_path
    timeout_ms = _gate_ms(spec)
    storage: dict = {}
    for name in _actors_for_gate(spec):
        row = {"actor": name, "path": "deterministic", "steps": 0,
               "navigate_ms": 0, "ms": 0}
        rows.append(row)
        actor_started = time.monotonic()
        context = await browser.new_context()
        cast: dict = {}
        try:
            page = await context.new_page()
            # The gate has its own context, so it used to be invisible: the
            # Live pane stayed on the previous run for the whole sign-in,
            # which is the slowest and most failure-prone part of a run.
            if frames is not None:
                cast["cast"] = await _start_cast(page, frames)
            creds = spec["actors"][name]
            _gate_step(on_step, "navigate", login_path)
            navigate_started = time.monotonic()
            await page.goto(base + login_path, timeout=timeout_ms * 2)
            row["navigate_ms"] = int(
                (time.monotonic() - navigate_started) * 1000,
            )
            missing = await _gate_missing(page)
            if missing and clients is not None:
                # It escalates when it cannot FIND the login, never when the
                # login answered and said no. A wrong password is already one
                # clear failure with the 401 to prove it, and handing that to
                # an agent would only resubmit the same password.
                _gate_step(on_step, "escalate", f"no {missing} — handing over")
                reason, detail, taken = await _gate_agent(
                    page, spec, name, clients, on_step, timeout_ms,
                )
                row["path"] = "agent"
                row["steps"] = taken
                if reason is not None:
                    return storage, reason, detail
                storage[name] = await context.storage_state()
                continue
            if missing:
                # Naming what was missing beats a bare timeout: the usual cause
                # is login_path pointing somewhere without a login form.
                return storage, "credentials", (
                    f"no {missing} at {page.url} — check the login path"
                )
            _gate_step(on_step, "fill", f"as {name}")
            email = await _first_visible(page, _EMAIL_FIELD)
            secret = await _first_visible(page, _PASSWORD_FIELD)
            await email.fill(creds["email"], timeout=timeout_ms)
            await secret.fill(creds["password"], timeout=timeout_ms)
            auth = _watch_auth(page)
            clicked, seen = await _submit_login(page, timeout_ms)
            if clicked is None and clients is not None:
                # Also a find failure, and the fields are already filled --
                # _prefill leaves a non-empty field alone, so the agent picks
                # up exactly where this left off.
                _gate_step(on_step, "escalate", "no submit button — handing over")
                reason, detail, taken = await _gate_agent(
                    page, spec, name, clients, on_step, timeout_ms,
                )
                row["path"] = "agent"
                row["steps"] = taken
                if reason is not None:
                    return storage, reason, detail
                storage[name] = await context.storage_state()
                continue
            if clicked is None:
                return storage, "credentials", (
                    f"no submit button at {page.url}; buttons seen: {seen}"
                )
            _gate_step(
                on_step,
                "submit",
                f"clicked {clicked!r}, waiting up to {timeout_ms // 1000}s",
            )
            reason, detail = await _gate_result(
                page, timeout_ms, clicked, auth,
            )
            if reason is not None:
                return storage, reason, f"actor {name}: {detail}"
            _gate_step(on_step, "signed_in", f"as {name}")
            storage[name] = await context.storage_state()
        finally:
            row["ms"] = int((time.monotonic() - actor_started) * 1000)
            await _stop_cast(cast)
            await context.close()
    return storage, None, ""


_CORPUS = "http://127.0.0.1:8767"
_ACTIONABLE = frozenset({"click", "fill", "select"})
_NON_ACTIONS = frozenset({"DONE", "BLOCKED"})
_CLOSED_EMPTY = """() => {
  const nodes = document.querySelectorAll("*");
  for (const el of nodes) {
    const tag = el.tagName || "";
    if (!tag.includes("-") || el.shadowRoot !== null) continue;
    if (el.childNodes.length !== 0) continue;
    return true;
  }
  return false;
}"""


class _GraphState(TypedDict, total=False):
    n: int


def unsupported_widget(snapshot: dict) -> bool:
    if not snapshot.get("closed_empty_custom"):
        return False
    actions = snapshot.get("actions") or []
    for action in actions:
        if action.get("kind") in _ACTIONABLE:
            return False
    return True


def _zero_totals() -> dict:
    return {
        "ticks": 0,
        "jev_calls": 0,
        "slm_calls": 0,
        "replans": 0,
        "tokens": 0,
        "wall_clock_ms": 0,
        "text_bytes": 0,
    }


def _running(live) -> dict:
    """The cost so far, on every event, so the pane can show a live counter."""
    return {
        "jev_calls": int(live.get("jev_calls") or 0),
        "slm_calls": int(live.get("slm_calls") or 0),
        "replans": int(live.get("replans") or 0),
        "tokens": int(live.get("tokens") or 0),
        "text_bytes": int(live.get("text_bytes") or 0),
    }


def _usage_tokens(choice) -> int:
    usage = choice.get("usage") if isinstance(choice, dict) else None
    if not isinstance(usage, dict):
        return 0
    total = usage.get("total_tokens")
    if type(total) is not int:
        return 0
    return total


def _note_jev(live, choice) -> None:
    live["jev_calls"] = int(live.get("jev_calls") or 0) + 1
    live["tokens"] = int(live.get("tokens") or 0) + _usage_tokens(choice)


def _observe_ticks(live) -> int:
    ticks = 0
    for event in live["events"]:
        if event["node"] == "observe":
            ticks += 1
    return ticks


_LABEL_CAP = 12


def _keep_label(live, bucket: str, label) -> None:
    """A bounded, sorted, de-duplicated set of labels.

    Counting kinds told us a field was offered on every tick; it did not say
    WHICH field, and one fill per tick -- never two -- suggests the one on
    offer was a search box rather than the cell the scenario needs. Three
    hypotheses died for want of this.

    Bounded because a long run on a big grid would otherwise grow the result
    without limit. Already redacted: observe() runs redact() over the
    snapshot before any of this sees it.
    """
    if live is None:
        return
    text = str(label if label is not None else "").strip()
    if not text:
        return
    held = live.setdefault(bucket, [])
    if text in held or len(held) >= _LABEL_CAP:
        return
    held.append(text)


def _note_act(live, action) -> None:
    """What the act actually reached for, by label."""
    if live is None or not isinstance(action, dict):
        return
    _keep_label(live, "clicked_labels", action.get("label"))


def _note_marker(live, snapshot) -> None:
    """How often this exact page state has been seen in this milestone.

    `effect == "changed"` is already a marker inequality -- `_settled`
    returns `fresh.get("marker") != before` -- so the loop fingerprints the
    page every tick. Thrashing's signature is the marker REPEATING: an agent
    flipping between two cards changes the page on every tick, so
    no_effect_streak sits at zero and nothing notices it is stuck.

    A hash, not the marker. The marker carries `text` up to 6000 chars and
    `semantics` up to 250 dicts, so keeping the raw values is tens of KB a
    milestone. sha256 and not sha1 because CI runs semgrep and sha1 draws a
    finding for no gain -- this is a fingerprint, not a security boundary.
    """
    if live is None:
        return
    raw = json.dumps(snapshot.get("marker"), sort_keys=True, default=str)
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]
    live["marker_hash"] = digest
    tally = live.setdefault("marker_seen", {})
    tally[digest] = tally.get(digest, 0) + 1


def _note_menu(live, snapshot) -> None:
    """What the decider was offered this tick, counted by kind.

    A run reported "nothing typed yet" and it took a trace dig to learn the
    snapshot never classified the cell as fillable -- so TYPE_TEXT was never
    in reach and Jev chose correctly from a menu that lacked it. fill_ticks
    is the number that says so: zero means the run could never have typed,
    whatever the decider did.
    """
    if live is None:
        return
    offered = live.setdefault("offered", {})
    fills = 0
    for action in (snapshot or {}).get("actions") or []:
        kind = str((action or {}).get("kind") or "")
        if not kind:
            continue
        offered[kind] = int(offered.get(kind) or 0) + 1
        if kind == "fill":
            fills += 1
            _keep_label(live, "fill_labels", (action or {}).get("label"))
    if fills:
        live["fill_ticks"] = int(live.get("fill_ticks") or 0) + 1
    # snapshot.js caps the list at 250 and reports the overflow, which
    # nothing read. A fillable cell past the cap is invisible to the decider
    # however well it was classified, so fill_ticks of 0 would be blamed on
    # classification when the cause was truncation. Worst tick, not a sum:
    # the question is whether the menu was ever incomplete.
    omitted = (snapshot or {}).get("omitted_actions")
    if isinstance(omitted, int) and omitted > 0:
        live["omitted_actions"] = max(
            int(live.get("omitted_actions") or 0), omitted,
        )
        live["truncated_ticks"] = int(live.get("truncated_ticks") or 0) + 1


def _note_choice(live, decision) -> None:
    """Which operation the decider picked. Absent beats zero: a key that
    never appears says the run never reached for it."""
    if live is None or not isinstance(decision, dict):
        return
    operation = str(decision.get("operation") or "")
    if not operation:
        return
    chose = live.setdefault("chose", {})
    chose[operation] = int(chose.get(operation) or 0) + 1


def _note_rung(live, rung) -> None:
    """How the act resolved its element. Rung 4 is a blind click at
    coordinates; half the acts in one real run landed there, which says more
    about snapshot quality than any single verdict does."""
    if live is None or rung is None:
        return
    rungs = live.setdefault("rungs", {})
    key = str(int(rung))
    rungs[key] = int(rungs.get(key) or 0) + 1


def _filled_totals(live) -> dict:
    totals = _running(live)
    totals["ticks"] = _observe_ticks(live)
    totals["wall_clock_ms"] = 0
    # End-of-run only, deliberately: _running is built for every SSE event
    # and these would bloat each one for no live benefit.
    totals["offered"] = dict(live.get("offered") or {})
    totals["fill_ticks"] = int(live.get("fill_ticks") or 0)
    totals["chose"] = dict(live.get("chose") or {})
    totals["rungs"] = dict(live.get("rungs") or {})
    totals["omitted_actions"] = int(live.get("omitted_actions") or 0)
    totals["truncated_ticks"] = int(live.get("truncated_ticks") or 0)
    totals["fill_labels"] = sorted(live.get("fill_labels") or [])
    totals["clicked_labels"] = sorted(live.get("clicked_labels") or [])
    return totals


def _finish(result, started):
    elapsed = time.perf_counter() - started
    result["totals"]["wall_clock_ms"] = int(elapsed * 1000)
    return result


def _stopped(reason: str) -> RunResult:
    return {
        "stop_reason": reason,
        "verdicts": [],
        "events": [],
        "totals": _zero_totals(),
        "assertion_doubt": {},
        "hint_override": {},
    }


def _corpus_base(spec) -> str:
    raw = spec.get("app_url") or _CORPUS
    return str(raw).rstrip("/")


def _start_url(base: str, start_path: str) -> str:
    path = start_path or "/"
    if not path.startswith("/"):
        path = "/" + path
    return base + path


def _actor_secrets(spec) -> list[str]:
    secrets: list[str] = []
    for actor in (spec.get("actors") or {}).values():
        for key in ("email", "password"):
            value = actor.get(key)
            if isinstance(value, str):
                secrets.append(value)
    return secrets


def _live_state(spec, brief: str) -> dict:
    return {
        "working_memory": [],
        # Run-scoped, like `typed` and `dead_controls`. _advance must never
        # clear this -- it is the one thing that outlives a milestone.
        "place": {
            "now": {"path": "", "title": "", "url": ""},
            # Redacted: this rides to the vendor in `state["place"]` on
            # every tick, same as `trail[0]` and `now`.
            "started": redact(
                {"path": str(spec.get("start_path") or "/")},
                _actor_secrets(spec),
            )["path"],
            "trail": [],
            "since_move": 0,
        },
        "place_cause": "start",
        "pending_no_effect": None,
        "dead_controls": {},
        "fair_look": False,
        "cannot_tell_streak": 0,
        "no_effect_streak": 0,
        "milestone_steps": 0,
        "milestone_moves": 0,
        "steps": 0,
        "per_milestone_steps": spec["per_milestone_steps"],
        "max_steps": spec["max_steps"],
        "no_effect_limit": int(spec.get("no_effect_limit") or 3),
        "settle_ms": int(spec.get("settle_ms") or _SETTLE_MS),
        "inflight": {},
        "k": spec["k"],
        "milestone_index": 0,
        "captures": {},
        "marker_seen": {},
        "marker_hash": "",
        "verdicts": [],
        "events": [],
        "stop_reason": None,
        "route": "end",
        "snapshot": {},
        "brief": brief,
        "tick": 0,
        "jev_calls": 0,
        # The planner brief is spent before this state exists.
        "slm_calls": 1,
        "tokens": 0,
        "text_bytes": 0,
        "goal": spec["goal"],
        "hint": "",
        "test_data": str(spec.get("test_data") or ""),
        "typed": [],
        "document_5xx": False,
        "decision": {},
        "outcome": {},
        "escalate": "",
        "judged_index": 0,
        "first_look_done": False,
        "replans": 0,
        "distress_this_milestone": False,
        "hint_override": {},
        "assertion_doubt": {},
    }


def _arm_document(page, live: dict) -> None:
    def hear(response) -> None:
        if response.status < 500:
            return
        if response.request.resource_type != "document":
            return
        if response.frame != page.main_frame:
            return
        live["document_5xx"] = True

    page.on("response", hear)
    # Armed here rather than per-action so a request that outlives the action
    # that started it still counts against the next settle. Every page the
    # run switches to gets this through holder["arm"].
    page.on("request", lambda request: _began(live, request))
    page.on("requestfinished", lambda request: _ended(live, request))
    page.on("requestfailed", lambda request: _ended(live, request))


def _next_tick(live) -> None:
    live["tick"] = int(live.get("tick") or 0) + 1


def _reason_shown(live, reason: str) -> bool:
    events = live.get("events") or []
    for event in events:
        payload = event.get("payload") or {}
        if payload.get("stop_reason") == reason:
            return True
    return False


def _emit_stop(emit, run_id: str, reason: str, detail: str = "") -> None:
    # node was "observe", which is why a gate failure read as "OBSERVE
    # navigator_stuck" -- a stop that happened before the first observe,
    # labelled as one.
    emit({
        "run_id": run_id,
        "tick": 0,
        "node": "error",
        "payload": {"stop_reason": reason, "detail": detail},
        "ts": datetime.now(timezone.utc).isoformat(),
    })


def _emit(live, emit, run_id: str, node: str, payload: dict) -> None:
    event: LabEvent = {
        "run_id": run_id,
        "tick": int(live.get("tick") or 0),
        "node": node,
        "payload": payload,
        # Running totals on every event, including replans beside jev_calls
        # and slm_calls. They used to arrive only with the final result.
        "totals": _running(live),
        "ts": datetime.now(timezone.utc).isoformat(),
    }
    live["events"].append(event)
    emit(event)


def _touch(live) -> dict:
    return {"n": live["tick"]}


def _memory_action(live, decision) -> str:
    operation = decision.get("operation") or "action"
    target = decision.get("target")
    label = ""
    for action in live["snapshot"].get("actions") or []:
        if action.get("id") == target:
            label = str(action.get("label") or "")
            break
    if not label:
        return operation
    return f"{operation} {label}"


def _track_verdict(live, verdict: str) -> None:
    if verdict == "CANNOT_TELL":
        live["cannot_tell_streak"] += 1
        return
    if verdict == "NOT_YET":
        live["cannot_tell_streak"] = 0


def settled_reason(verdicts) -> str:
    """How a run that reached the end of its milestones should report.

    unmet outranks unproven: a milestone that was never met is a stronger
    statement than one that was met without proof. An absent `unproven` key
    reads as proven, so results written before the flag existed do not all
    turn amber.
    """
    seen = list(verdicts or [])
    if not seen:
        return "unmet"
    if any(one.get("verdict") != "MET" for one in seen):
        return "unmet"
    if any(one.get("unproven") for one in seen):
        return "unproven"
    return "scenario_complete"


def unproven(live) -> bool:
    """MET, but nothing the agent did made it so.

    Adjudicate runs before Decide on purpose, because a milestone can
    legitimately be true on arrival. The cost is that an assertion naming a
    CONTROL rather than an EFFECT -- `text_visible "Save"`, when Save is a
    button that sits there before anybody presses it -- passes on the first
    look, with the run never touching the thing it was meant to test.

    That cannot be an error; sometimes arriving IS the milestone. So it is
    reported instead. An action that was attempted and did nothing does not
    count as proof either: a page that merely finished loading between two
    adjudications is the same false pass wearing a step.

    Own-window moves alone were not enough. milestone_moves resets at every
    boundary, so an agent that works AHEAD -- clicking Apply while still
    inside the previous milestone -- earned nothing for the milestone that
    described the work. The same scenario reported an identical flag in a
    run where Apply was clicked and one where it never was.

    Only a tick-1 baseline tells those apart: at the boundary both are
    already true. False before the agent acted at all, and true later, means
    the run made it true, whichever window the action landed in. A milestone
    the sweep could not judge is assumed true, the strict reading.
    """
    if int(live.get("milestone_moves") or 0) >= 1:
        return False
    baseline = live.get("baseline")
    if not isinstance(baseline, dict):
        # No sweep ran -- a gate failure ends before it. Behave as before.
        return True
    return bool(baseline.get(live.get("milestone_index"), True))


def _record_unmet(live, milestone, verdict: str, judged) -> None:
    """`_advance` was the only writer, so a failed milestone left no verdict.

    Spec §6.2 specifies `verdicts` as "per milestone, with evidence" -- without
    this a run that stops `unmet` returns a verdict list missing the very
    milestone that failed, and the report cannot say what was not reached.
    """
    live["verdicts"].append({
        "id": milestone.get("id") or "",
        "verdict": verdict,
        "detail": judged.get("detail") or "",
    })


def _advance(live, spec, milestone, judged) -> None:
    discard_pending(live)
    # Was .clear(), which left milestone 2 amnesiac: it could not know that
    # milestone 1 had already typed, clicked or arrived. A list shorter than
    # _CARRY_TICKS is kept whole -- del lst[:-3] removes nothing at len <= 3.
    memory = live["working_memory"]
    del memory[:-_CARRY_TICKS]
    for entry in memory:
        # Without the tag, "I already did this, last milestone" reads
        # identically to "I did this just now, for the one I am on".
        entry["earlier"] = True
    live["verdicts"].append({
        "id": milestone.get("id") or "",
        "verdict": "MET",
        "detail": judged.get("detail") or "",
        "unproven": unproven(live),
    })
    live["milestone_index"] += 1
    live["milestone_steps"] = 0
    live["milestone_moves"] = 0
    # Milestone-scoped, like the counters above. A cycle in m1 must not be
    # inherited by m2, and m2 must get its own rescue.
    live["marker_seen"] = {}
    live["distress_this_milestone"] = False
    live["fair_look"] = False
    live["cannot_tell_streak"] = 0
    if live["milestone_index"] >= len(spec["milestones"]):
        live["stop_reason"] = settled_reason(live["verdicts"])
        live["route"] = "end"
        return
    live["route"] = "prepare"


async def _open_context(browser, storage, actor):
    state = storage.get(actor) if actor else None
    if state is None:
        return await browser.new_context()
    return await browser.new_context(storage_state=state)


async def _close_context(context) -> None:
    if context is not None:
        await context.close()


async def _judge_infer(live, clients, assertion, text_trim: int) -> dict:
    """Tier 2 gets a bounded, counted extract -- not the whole action view.

    Spec §5.3/§6.7.1: the action view "is not sufficient for adjudication" and
    tier 2 needs a targeted extract, not the 6000-char blob. This previously
    shipped `snapshot["text"]` untrimmed AND left it out of `text_bytes`, so
    the adjudicator's egress exceeded the decider's while the one number the
    lab exists to produce (done-when 7) under-reported it.
    """
    text = live["snapshot"].get("text") or ""
    if not isinstance(text, str):
        text = str(text)
    extract = text[: int(text_trim)]
    live["text_bytes"] = int(live.get("text_bytes") or 0) + len(extract)
    payload = adjudicator_payload(
        extract,
        assertion,
        live["cannot_tell_streak"],
        live.get("place"),
        avoid_lines(live.get("brief") or ""),
    )
    choice = await asyncio.to_thread(clients["adjudicator"].choose, payload)
    _note_jev(live, choice)
    verdict = choice["operation"]
    return {"verdict": verdict, "tier": 2, "detail": verdict}


async def _judge_one(page, live, clients, spec, assertion) -> dict:
    if assertion.get("kind") == "infer":
        return await _judge_infer(live, clients, assertion, spec["text_trim"])
    return await adjudicate_structural(
        page, assertion, live["captures"], live.get("typed"),
    )


async def _judge(page, live, clients, spec) -> dict:
    assertion = spec["milestones"][live["milestone_index"]]["assertion"]
    return await _judge_one(page, live, clients, spec, assertion)


# Read-only kinds only. `capture` writes live["captures"] and real
# compare_capture assertions read that map; `compare_capture` raises KeyError
# on a name no real assertion captured; `all` can nest either. An ad-hoc
# check must never be able to corrupt the run's own evidence.
_CHECK_KINDS = frozenset({"text_visible", "text_absent", "infer"})


async def _replan_check(page, live, clients, spec, assertion) -> dict:
    """A hypothesis test for the replanner. Never raises.

    text_visible/text_absent go through Playwright locators, which search
    the whole DOM and are not viewport-bound. `infer` judges
    snapshot["text"], which is the fold -- the prompt says so, because a
    model that believes otherwise will misread a NOT_YET.

    A result can only inform a hint or the doubt. It never advances
    milestone_index, never touches verdicts, and never alters a verdict --
    including when it finds a later milestone already true, which is
    evidence for the hint and not a pass.
    """
    if not isinstance(assertion, dict):
        return {"error": "check needs an assertion object"}
    kind = assertion.get("kind")
    if not isinstance(kind, str):
        return {"error": "check kind must be a string"}
    if kind not in _CHECK_KINDS:
        return {"error": f"check cannot use kind {kind!r}"}
    try:
        judged = await _judge_one(page, live, clients, spec, assertion)
    except Exception as err:
        return {"error": type(err).__name__}
    return {"kind": str(kind), "verdict": judged.get("verdict")}


async def baseline_sweep(page, live, clients, spec) -> dict:
    """Which milestones were already true before the agent acted.

    Runs once, on the first observe: the page has loaded and signed in, and
    nothing has been decided or acted on yet. A milestone true HERE can
    never be demonstrated by the run, whatever happens later. One judgement
    per milestone -- free for a structural assertion, one Jev call for an
    `infer` one, so the cost is visible in jev_calls like everything else.

    A judgement that raises is recorded True: the strict reading, so a
    sweep that could not tell cannot hand out a pass.
    """
    found: dict = {}
    for index, milestone in enumerate(spec.get("milestones") or []):
        assertion = (milestone or {}).get("assertion") or {}
        try:
            judged = await _judge_one(page, live, clients, spec, assertion)
            found[index] = judged.get("verdict") == "MET"
        except Exception:
            found[index] = True
    return found


async def _observe_stop(page, live, snapshot, closed: bool) -> str | None:
    probed = dict(snapshot)
    probed["closed_empty_custom"] = closed
    if unsupported_widget(probed):
        return "unsupported_widget"
    if live.get("document_5xx"):
        return "unrecoverable"
    if await page.locator('[data-error-page="true"]').count():
        return "unrecoverable"
    # Spec §6.4.1: the trigger is a password field that REAPPEARED, not any
    # password field. Without the `seen_authenticated` latch a journey that
    # legitimately starts on a login screen is charged `unrecoverable` on tick
    # 1 -- and the parent spec's own login milestone (§4.1 asserts a password
    # field is ABSENT on the protected path) could never be evaluated, because
    # reaching a login page would end the run first.
    if not await page.locator(_PASSWORD_FIELD).count():
        live["seen_authenticated"] = True
    elif live.get("seen_authenticated"):
        return "unrecoverable"
    return None


async def _apply_verb(verb, holder, storage) -> None:
    previous = holder["page"]
    await prepare(previous, holder["context"], verb, storage, holder)
    current = holder["page"]
    if current is previous:
        return
    holder["context"] = current.context
    await _retarget(holder, previous)


# `finish` consumes one of these, so distress gets at most two tool calls --
# which is the same number as _REPLAN_CHECKS. The two caps are one
# constraint stated twice, so neither can be raised without the other.
_REPLAN_TURNS = 3
_REPLAN_CHECKS = 2


def _replan_payload(live, spec, mode: str, reason: str) -> dict:
    """What the replanner is told. Everything here is already in `live`.

    There is no page-reading tool because there is nothing one could add:
    snapshot["text"] is here untrimmed, snapshot["hidden"] already names up
    to 15 off-screen controls with above/below/side, and `check` with
    text_visible searches the whole DOM.
    """
    total = len(spec["milestones"])
    index = int(live.get("milestone_index") or 0)
    judged = int(live.get("judged_index") or 0)
    snapshot = live.get("snapshot") or {}
    passed = {one.get("id") for one in live.get("verdicts") or []}
    payload = {
        "mode": mode,
        "goal": spec["goal"],
        "brief": live.get("brief") or "",
        "page": {
            "url": snapshot.get("url"),
            "title": snapshot.get("title"),
            "text": snapshot.get("text") or "",
            "hidden": snapshot.get("hidden"),
            "scroll": snapshot.get("scroll"),
        },
        "place": live.get("place"),
        "recent_actions": live.get("working_memory") or [],
        "dead_controls": sorted(live.get("dead_controls") or {}),
        "milestones": [
            {
                "index": at,
                "id": one.get("id") or "",
                "description": one.get("description") or "",
                "hint": (live.get("hint_override") or {}).get(at, {}).get(
                    "text", one.get("hint") or "",
                ),
                "assertion": one.get("assertion") or {},
                "passed": (one.get("id") or "") in passed,
            }
            for at, one in enumerate(spec["milestones"])
        ],
        "judged": {
            "index": judged,
            "assertion": (spec["milestones"][judged].get("assertion") or {}
                          if judged < total else {}),
        },
        # observe already swept these on tick 1: true on arrival, so never
        # demonstrable by the run however it ends.
        "true_on_arrival": sorted(
            str(at) for at, was in (live.get("baseline") or {}).items() if was
        ),
    }
    if mode != "first_look":
        # The cursor. Later indexes may be rewritten with it. None on a
        # final MET: there is no next hint to ask for.
        payload["steer_index"] = index if index < total else None
    if mode == "distress":
        payload["signal"] = reason
    return payload


def _replan_user(body: dict, spec) -> str:
    """The string handed to Planner.replan, secrets already removed.

    Goal, brief, descriptions, hints and assertions all ride in this dict.
    Scrubbing named fields missed whichever one was added next.
    """
    clean = redact(body, _actor_secrets(spec))
    return json.dumps(clean, default=str)


# Measured on aurora-demand-fake-commit, 2026-10-07: one first look took
# 196 SECONDS and a later firing 85, against 2-18s for every tick carrying
# only Jev calls. httpx's `timeout=30.0` is a per-READ bound -- the
# documented maximum wait for ONE chunk -- so a server that sends headers
# and then trickles the body resets it on every chunk and the total wait is
# unbounded. A queued OpenRouter request is that shape. The graph cannot
# advance while a node waits, so an unbounded call reads as the whole run
# hanging on the node BEFORE it, which is where the operator was looking.
_REPLAN_WAIT_S = 45.0


async def _replan_ask(live, clients, user: str) -> dict:
    """One bounded call to the replanner, accounted before it is made.

    `wait_for` cancels the AWAIT, not the thread: the HTTP call runs on
    until httpx gives up on it. That is the price of httpx having no total
    timeout, and it is bounded -- a run makes at most 1 + M + 3M of these
    and each ends on its own eventually. Unblocking the graph is worth a
    thread that outlives its usefulness.
    """
    # Before the call: a vendor error, or this bound, still sent the bytes.
    _note_slm(live, user)
    return await asyncio.wait_for(
        asyncio.to_thread(clients["planner"].replan, user),
        timeout=_REPLAN_WAIT_S,
    )


async def _replan_turns(live, spec, clients, page, payload) -> dict:
    """Distress only. At most _REPLAN_TURNS exchanges, `finish` being one."""
    checks = 0
    results: list = []
    for _turn in range(_REPLAN_TURNS):
        user = _replan_user({**payload, "check_results": results}, spec)
        reply = await _replan_ask(live, clients, user)
        if not isinstance(reply, dict):
            raise ValueError("replan reply is not an object")
        tool = reply.get("tool")
        if tool in (None, "finish"):
            return reply
        if tool != "check":
            raise ValueError(f"unknown replan tool: {tool!r}")
        if checks >= _REPLAN_CHECKS:
            results.append({"error": f"at most {_REPLAN_CHECKS} checks"})
            continue
        checks += 1
        results.append(await _replan_check(
            page, live, clients, spec,
            (reply.get("args") or {}).get("assertion"),
        ))
    raise ValueError("replan used every turn without finishing")


def _compile_journey(live, spec, clients, holder, storage, emit, run_id):
    async def prepare_node(_state):
        _next_tick(live)
        live["carry_tick"] = True
        milestone = spec["milestones"][live["milestone_index"]]
        verbs = milestone.get("before") or []
        if not verbs:
            _emit(live, emit, run_id, "prepare", {"verb": None})
            return _touch(live)
        for verb in verbs:
            await _apply_verb(verb, holder, storage)
            # Forward-looking. Neither verb that exists today changes the
            # path -- reload stays put and switch_actor goes to page.url --
            # so note_place always discards this. It is here so a verb that
            # DOES navigate is attributed correctly rather than as a
            # redirect. The mechanism itself is covered by
            # test_place.py::test_the_cause_is_consumed_not_remembered.
            live["place_cause"] = str(verb.get("verb") or "prepare")
            # A reload or an actor switch is the agent changing the world, so
            # it is proof. Without this the persistence pattern -- act, then
            # reload, then re-check -- reported the strongest assertion
            # available as unproven, which is backwards.
            live["milestone_moves"] = int(live.get("milestone_moves") or 0) + 1
            _emit(live, emit, run_id, "prepare", {"verb": verb.get("verb")})
        return _touch(live)

    async def observe_node(_state):
        if not live.pop("carry_tick", False):
            _next_tick(live)
        if live.get("stop_reason"):
            _emit(live, emit, run_id, "observe", {
                "stop_reason": live["stop_reason"],
            })
            return _touch(live)
        page = holder["page"]
        cdp = await page.context.new_cdp_session(page)
        try:
            # Adjudicate runs straight after this, so the snapshot it judges
            # has to be of a page that has finished moving. prepare() can
            # navigate too, so settling only inside act() is not enough.
            raw = await _await_quiet(page, cdp, live, _budget_ms(live))
            closed = await page.evaluate(_CLOSED_EMPTY)
        finally:
            await cdp.detach()
        snapshot = redact(raw, _actor_secrets(spec))
        live["snapshot"] = snapshot
        note_place(live, snapshot)
        _note_menu(live, snapshot)
        _note_marker(live, snapshot)
        if "baseline" not in live:
            # Before anything is decided or acted on. What is true now is
            # true on arrival, and cannot be credited to the run.
            live["baseline"] = await baseline_sweep(
                page, live, clients, spec,
            )
        trimmed = _trimmed_text(snapshot, spec["text_trim"])
        live["text_bytes"] = int(live.get("text_bytes") or 0) + len(trimmed)
        await _still(page, live, holder.get("run_dir"))
        stop = await _observe_stop(page, live, snapshot, bool(closed))
        actions = snapshot.get("actions") or []
        if not isinstance(actions, list):
            actions = []
        payload = {
            "url": snapshot.get("url"),
            "marker": snapshot.get("marker"),
            "action_count": len(actions),
            # A COPY. `live["place"]` mutates in place every tick, and
            # `_emit` stores the event in `live["events"]` -- share the
            # reference and every recorded tick ends up showing the final
            # state of the run rather than its own.
            "place": copy.deepcopy(live["place"]),
        }
        if stop:
            payload["stop_reason"] = stop
            live["stop_reason"] = stop
        _emit(live, emit, run_id, "observe", payload)
        return _touch(live)

    async def adjudicate_node(_state):
        judged = await _judge(holder["page"], live, clients, spec)
        verdict = judged["verdict"]
        _track_verdict(live, verdict)
        note_fair_look(live, verdict)
        # after_model runs only after a model call, so it would decide first.
        reason = classify_stop(live)
        milestone = spec["milestones"][live["milestone_index"]]
        # Before the MET branch, on purpose, and easy to "tidy" into a bug.
        # _advance zeroes the counters and bumps the index; commit_pending --
        # the ONLY thing that adds to no_effect_streak -- runs below in the
        # else. Both stashes therefore read the counters exactly where
        # classify_stop just read them, before the +1, which is what leaves
        # one decide/act between the crossing and the stop.
        live["judged_index"] = live["milestone_index"]
        live["escalate"] = (
            "boundary" if verdict == "MET" else _distress(live)
        )
        payload = {
            "verdict": verdict,
            "tier": judged.get("tier"),
            "milestone": milestone.get("id") or "",
            "detail": judged.get("detail") or "",
        }
        if verdict == "MET":
            payload["unproven"] = unproven(live)
            _advance(live, spec, milestone, judged)
        elif reason:
            _record_unmet(live, milestone, verdict, judged)
            live["stop_reason"] = reason
            live["route"] = "end"
        else:
            dropped = commit_pending(live)
            if dropped:
                payload["dropped"] = dropped.split("|")[1] or dropped
            live["route"] = "decide"
        stopped = live.get("stop_reason")
        if isinstance(stopped, str) and stopped:
            payload["stop_reason"] = stopped
            cause = live.get("stop_cause")
            if isinstance(cause, str) and cause:
                payload["cause"] = cause
        payload["route"] = live["route"]
        _emit(live, emit, run_id, "adjudicate", payload)
        return _touch(live)

    async def decide_node(_state):
        milestone = spec["milestones"][live["milestone_index"]]
        # One resolution, both readers. Act reads live["hint"] when the text
        # model has to write a value; the payload below carries it to Jev.
        hint = _hint_for(live, milestone)
        live["hint"] = hint
        payload = decider_payload(
            live["snapshot"],
            spec["goal"],
            live["brief"],
            hint,
            live["working_memory"],
            live["dead_controls"],
            spec["text_trim"],
            live["place"],
        )
        # Before the call, so a payload that kills the vendor call is still
        # on disk afterwards. Off the event loop: it writes a file.
        await asyncio.to_thread(
            record_payload,
            holder.get("run_dir"),
            int(live.get("tick") or 0),
            payload,
            _actor_secrets(spec),
        )
        decision = await asyncio.to_thread(clients["decider"].choose, payload)
        _note_jev(live, decision)
        live["decision"] = decision
        _note_choice(live, decision)
        _emit(live, emit, run_id, "decide", {
            "operation": decision.get("operation"),
            "target": decision.get("target"),
            "confidence": decision.get("confidence"),
            "latency_ms": decision.get("latency_ms"),
        })
        return _touch(live)

    async def act_node(_state):
        outcome = await act(
            holder["page"],
            live["snapshot"],
            live["decision"],
            spec.get("bindings") or {},
            clients["text"],
            live,
        )
        # Any action may have navigated. Claiming it did is wrong only when
        # the path did not change, and note_place ignores the cause then.
        live["place_cause"] = "acted"
        live["outcome"] = outcome
        _note_rung(live, outcome["rung"])
        _note_act(live, _lookup_action(
            live["snapshot"], (live["decision"] or {}).get("target"),
        ))
        payload = {
            "effect": outcome["effect"],
            "reason": outcome["reason"],
            "rung": outcome["rung"],
            "action_key": outcome["action_key"],
        }
        for key in ("value", "source"):
            if outcome.get(key):
                payload[key] = outcome[key]
        shot = live.get("screenshot")
        if isinstance(shot, str) and shot:
            payload["screenshot"] = shot
        _emit(live, emit, run_id, "act", payload)
        return _touch(live)

    async def reduce_node(_state):
        outcome = live["outcome"]
        operation = (live["decision"] or {}).get("operation") or ""
        append_memory(live, {
            "action": _memory_action(live, live["decision"]),
            "effect": outcome["effect"],
            "reason": outcome.get("reason"),
        })
        note_effect(live, str(outcome.get("effect") or ""))
        if outcome["effect"] in ("changed", "rejected"):
            # What makes a MET verdict evidence rather than a coincidence.
            live["milestone_moves"] = int(live.get("milestone_moves") or 0) + 1
        if outcome["effect"] == "no_effect" and operation not in _NON_ACTIONS:
            note_no_effect(
                live,
                outcome.get("action_key"),
                _lookup_action(
                    live["snapshot"], (live["decision"] or {}).get("target"),
                ),
            )
        live["steps"] += 1
        live["milestone_steps"] += 1
        if operation == "BLOCKED":
            live["stop_reason"] = "navigator_stuck"
            # Not a budget. Raising the step limits would not change it, and
            # without saying so this is indistinguishable from running out.
            live["stop_cause"] = "Jev said it is blocked on this page"
        payload = {
            "effect": outcome["effect"],
            "working_memory": len(live["working_memory"]),
            "dead_controls": len(live["dead_controls"]),
        }
        if live.get("stop_reason"):
            payload["stop_reason"] = live["stop_reason"]
            cause = live.get("stop_cause")
            if isinstance(cause, str) and cause:
                payload["cause"] = cause
        _emit(live, emit, run_id, "reduce", payload)
        return _touch(live)

    async def _replan_node(_state):
        """Judge, then re-steer. It may never write route, milestone_index,
        verdicts or any counter -- which being a separate node makes
        structural rather than a matter of reviewer discipline.
        """
        reason = str(live.get("escalate") or "")
        # Cleared on EVERY entry, including the no-op and failure paths, so a
        # stale reason cannot be consumed twice. This is hygiene; the
        # re-fire guard is the crossing test inside _distress.
        live["escalate"] = ""
        if not live.get("first_look_done"):
            # Every hint was authored before anything had seen the DOM.
            live["first_look_done"] = True
            mode = "first_look"
        elif reason == "boundary":
            mode = "boundary"
        elif reason:
            if live.get("distress_this_milestone"):
                # A second rewrite on the same milestone is likelier to
                # thrash the instruction than fix it. Emitted anyway: "the
                # cycle detector also fired" says it was badly stuck.
                _emit(live, emit, run_id, "replan", {
                    "mode": "distress",
                    "signal": reason,
                    "hints": [],
                    "skipped": "already replanned this milestone",
                })
                return _touch(live)
            live["distress_this_milestone"] = True
            mode = "distress"
        else:
            return _touch(live)
        live["replans"] = int(live.get("replans") or 0) + 1
        tick = int(live.get("tick") or 0)
        try:
            payload = _replan_payload(live, spec, mode, reason)
            if mode == "distress":
                reply = await _replan_turns(
                    live, spec, clients, holder["page"], payload,
                )
            else:
                user = _replan_user(payload, spec)
                reply = await _replan_ask(live, clients, user)
            if not isinstance(reply, dict):
                raise ValueError("replan reply is not an object")
            accepted, rejected = _validated_hints(live, spec, reply, mode)
            if accepted and live.get("route") == "end":
                # No decide will read it. The doubt is still kept: a terminal
                # tick is where an unfalsifiable assertion most needs saying.
                rejected = rejected + ["the run is ending, no hint is read"]
                accepted = []
            _apply_hints(live, spec, accepted, tick)
            doubt = _apply_doubt(live, reply, tick, spec=spec)
        except (Exception, VendorDown) as err:
            _emit(live, emit, run_id, "replan", {
                "mode": mode,
                "signal": reason,
                "hints": [],
                "failed": type(err).__name__,
            })
            return _touch(live)
        said = {"mode": mode, "signal": reason, "hints": accepted,
                "judged": int(live.get("judged_index") or 0)}
        if rejected:
            said["rejected"] = rejected
        if doubt:
            said["doubt"] = doubt["reason"]
        _emit(live, emit, run_id, "replan", said)
        return _touch(live)

    def _route_observe(_state) -> str:
        if live.get("stop_reason"):
            return "end"
        return "adjudicate"

    def _route_after_replan(_state) -> str:
        return live["route"]

    graph = StateGraph(_GraphState)
    graph.add_node("prepare", prepare_node)
    graph.add_node("observe", observe_node)
    graph.add_node("adjudicate", adjudicate_node)
    graph.add_node("replan", _replan_node)
    graph.add_node("decide", decide_node)
    graph.add_node("act", act_node)
    graph.add_node("reduce", reduce_node)
    graph.add_edge(START, "prepare")
    graph.add_edge("prepare", "observe")
    graph.add_conditional_edges(
        "observe",
        _route_observe,
        {"adjudicate": "adjudicate", "end": END},
    )
    # Unconditional: replan is a pass-through that no-ops unless escalated.
    # Routing it this way is what makes "decide is unreachable without
    # replan" structural, which the first look depends on.
    graph.add_edge("adjudicate", "replan")
    graph.add_conditional_edges(
        "replan",
        _route_after_replan,
        {"prepare": "prepare", "decide": "decide", "end": END},
    )
    graph.add_edge("decide", "act")
    graph.add_edge("act", "reduce")
    graph.add_edge("reduce", "observe")
    return graph.compile()


def _offer_frame(frames, data: bytes) -> None:
    if frames is None:
        return
    frames.push(data)


def _ack_done(pending: set, task: asyncio.Task) -> None:
    pending.discard(task)
    if task.cancelled():
        return
    task.exception()


async def _start_cast(page, frames):
    session = await page.context.new_cdp_session(page)
    pending: set[asyncio.Task] = set()
    state = {"open": True, "session": session}

    def _on_frame(params: dict) -> None:
        if not state["open"]:
            return
        raw = params.get("data")
        if isinstance(raw, str):
            _offer_frame(frames, base64.b64decode(raw))
        if "sessionId" not in params:
            return
        task = asyncio.ensure_future(session.send(
            "Page.screencastFrameAck",
            {"sessionId": params["sessionId"]},
        ))
        pending.add(task)
        task.add_done_callback(lambda done: _ack_done(pending, done))

    session.on("Page.screencastFrame", _on_frame)
    await session.send("Page.startScreencast", {"format": "png"})
    return state


async def _stop_cast(holder) -> None:
    state = holder.get("cast")
    holder["cast"] = None
    if not state:
        return
    state["open"] = False
    session = state.get("session")
    if session is None:
        return
    try:
        await session.send("Page.stopScreencast")
    except Exception:
        return
    try:
        await session.detach()
    except Exception:
        return


async def _still(page, live, run_dir) -> None:
    if run_dir is None:
        return
    count = int(live.get("stills") or 0) + 1
    live["stills"] = count
    name = f"tick-{count:02d}.png"
    dest = Path(run_dir) / name
    await page.screenshot(path=str(dest))
    live["screenshot"] = name


def _journey_id(spec) -> str:
    given = spec.get("run_id")
    if isinstance(given, str) and given.isalnum() and len(given) <= 64:
        return given
    return uuid.uuid4().hex


async def _retarget(holder, previous) -> None:
    old = previous.context
    await _stop_cast(holder)
    page = holder.get("page")
    if page is not None:
        holder["cast"] = await _start_cast(page, holder.get("frames"))
    if old is holder.get("traced"):
        return
    await old.tracing.stop()
    await old.close()


async def run_journey(spec, browser, clients, emit, frames=None) -> RunResult:
    started = time.perf_counter()
    run_id = _journey_id(spec)
    milestones = spec.get("milestones")
    if not isinstance(milestones, list) or len(milestones) < 1:
        _emit_stop(emit, run_id, "unmet")
        return _finish(_stopped("unmet"), started)
    brief = await asyncio.to_thread(
        clients["planner"].brief,
        spec["goal"],
        spec.get("ui_md") or "",
    )
    # The route plan goes to Jev on every step and to the text model on every
    # fill, and it was shown nowhere -- so the one thing in the run that is
    # actually a PLAN was the one thing the operator could not read.
    emit({
        "run_id": run_id,
        "tick": 0,
        "node": "plan",
        "payload": {"brief": brief},
        "totals": {
            "jev_calls": 0,
            "slm_calls": 1,
            "replans": 0,
            "tokens": 0,
            "text_bytes": 0,
        },
        "ts": datetime.now(timezone.utc).isoformat(),
    })
    base = _corpus_base(spec)

    def _gate_event(step: str, detail: str) -> None:
        emit({
            "run_id": run_id,
            "tick": 0,
            "node": "gate",
            "payload": {"step": step, "detail": detail},
            "ts": datetime.now(timezone.utc).isoformat(),
        })

    gate_notes: dict = {}
    storage, gate, gate_detail = await login_gate(
        browser, spec, base,
        frames=frames, on_step=_gate_event, clients=clients,
        notes=gate_notes,
    )
    if gate is not None:
        _emit_stop(emit, run_id, gate, gate_detail)
        # A failed sign-in is exactly when the path it took matters, so the
        # notes ride out on the stopped result too.
        stopped = _stopped(gate)
        stopped["gate"] = gate_notes.get("gate") or {}
        return _finish(stopped, started)
    context = await _open_context(browser, storage, spec.get("actor"))
    run_dir = Path(__file__).resolve().parent / "runs" / run_id
    await asyncio.to_thread(run_dir.mkdir, parents=True, exist_ok=True)
    holder: dict = {
        "page": None,
        "context": context,
        "run_dir": run_dir,
        "frames": frames,
    }
    try:
        await context.tracing.start(screenshots=True, snapshots=True)
        holder["traced"] = context
        page = await context.new_page()
        holder["page"] = page
        holder["cast"] = await _start_cast(page, frames)
        live = _live_state(spec, brief)
        holder["arm"] = lambda opened: _arm_document(opened, live)
        _arm_document(page, live)
        await page.goto(_start_url(base, spec["start_path"]))
        # Before the graph runs, so prepare_node's verb cannot claim the
        # opening entry. The trail always begins with where we came in.
        # Redacted like every other note_place caller: trail[0] is never
        # rewritten and rides to the vendor on every later tick, and
        # _path_of strips a query string but not a path segment.
        note_place(live, redact(
            {"url": page.url, "title": ""}, _actor_secrets(spec),
        ))
        live["k"] = spec["k"]
        graph = _compile_journey(
            live, spec, clients, holder, storage, emit, run_id,
        )
        await graph.ainvoke({"n": 0}, {"recursion_limit": 1000})
        reason = live["stop_reason"] or "unmet"
        if not _reason_shown(live, reason):
            _emit(live, emit, run_id, "reduce", {"stop_reason": reason})
        return _finish({
            "stop_reason": reason,
            "verdicts": live["verdicts"],
            # Keyed by milestone index, as strings once JSON has been
            # through it. The rail and the result join on the index; the
            # verdict text stays exactly as adjudicate wrote it.
            "assertion_doubt": {
                str(at): one
                for at, one in (live.get("assertion_doubt") or {}).items()
            },
            "hint_override": {
                str(at): one
                for at, one in (live.get("hint_override") or {}).items()
            },
            "events": live["events"],
            "totals": _filled_totals(live),
            "gate": gate_notes.get("gate") or {},
        }, started)
    finally:
        await _stop_cast(holder)
        traced = holder.get("traced")
        current = holder.get("context")
        switched = holder.get("switched")
        try:
            if traced is not None:
                await traced.tracing.stop(path=str(run_dir / "trace.zip"))
            if switched is not None and switched is not traced:
                switched_path = run_dir / "trace-after-switch.zip"
                await switched.tracing.stop(path=str(switched_path))
        finally:
            await _close_context(current)
            if traced is not None and traced is not current:
                await _close_context(traced)

