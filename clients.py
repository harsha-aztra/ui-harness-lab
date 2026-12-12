import json
import os
import time

import httpx
from httpx import Client as _HTTPXClient

_JEV_URL = "https://openrouter.ai/api/v1/systemone"
_JEV_MODEL = "~typesafe/jev-latest"
_TEXT_URL = "https://openrouter.ai/api/v1/chat/completions"
_TEXT_MODEL = "deepseek/deepseek-v4-flash-0731"
_TEXT_MAX_TOKENS = 4000
_TARGET_OPS = frozenset({"CLICK", "TYPE_TEXT", "SELECT", "SCROLL"})
_RETRY = frozenset({429, 503})
_BACKOFF = (0.5, 1.0)
_PLANNER_SYSTEM = (
    # _text_field requires {"text": "..."}, and response_format only forces
    # SOME json_object -- so the contract has to be stated here or the model
    # answers with its own shape and the parse fails.
    'Return a JSON object with one field, "text".\n'
    # Steps alone threw away everything else in the notes. The notes are the
    # only description of the app anyone gets: the decider reads this brief
    # on every step and never sees the notes themselves, so whatever does
    # not survive into here is lost for the whole run.
    "Its value is a short brief for an agent about to drive this app, in "
    "two labelled parts. It is CONTEXT, not a plan: describe the app, "
    "never the order to do things in.\n"
    # There used to be a STEPS list here. It was generated once, before the
    # run, and injected verbatim into every decider call after that with
    # nothing marking any step done -- so on tick 12 the agent was still
    # reading "CLICK approve on the Sales Review card" as a live
    # instruction, having done it on tick 3. That was the cycling.
    #
    # The milestones already are the sequence: ordered, adjudicated every
    # tick, struck off on MET. A second sequence, written from a static
    # document by something that cannot see the page and never advances,
    # could only compete with it.
    "ROUTES: one line per page the goal needs. Give its path, what the "
    "page is FOR, and what a user can do there -- not merely that it "
    "exists. Where two paths have similar names, say what tells them "
    "apart, because an agent that confuses them spends its whole budget on "
    "the wrong one. Say how to reach each from the others. Where the notes "
    "call a page mock, unwired or read-only, say so.\n"
    "AVOID: one line each for controls the notes call dead, disabled, "
    "mock or unwired, and for pages the goal does not need. An agent that "
    "does not know these will spend its whole budget on them.\n"
    "Use only what the notes state. Invent no paths and no controls. Keep "
    "the whole thing under 25 lines. Do not say whether a milestone passed."
)


_DRAFT_SYSTEM = (
    "You turn a scenario goal into a milestone checklist for a UI test. "
    'Return JSON: {"milestones": [...]}, three to six of them, in order. '
    "Each is "
    '{"id": "m1", "description": "<six words, what is true afterwards>", '
    '"assertion": {...}} and may carry '
    '"before": [{"verb": "reload"}] to re-fetch the page first.\n'
    "Assertion kinds:\n"
    '  {"kind": "typed_visible"} -- whatever the agent typed is on the page '
    "or in a field. USE THIS for any edit; never invent a literal value.\n"
    '  {"kind": "text_visible", "text": "..."} -- that exact string is '
    "rendered. Only for words the goal itself names.\n"
    '  {"kind": "text_absent", "text": "..."} -- that string is gone.\n'
    '  {"kind": "infer", "text": "<a yes/no question about the page>"} -- '
    "for anything you cannot express as a literal string.\n"
    "Describe EFFECTS, never controls: a button labelled Save is on the "
    "page before anyone presses it, so asserting it is visible proves "
    "nothing. After any save or submit, add a reload milestone that checks "
    "the same thing again -- that is what separates a real write from an "
    "optimistic one.\n"
    # Measured: "Apply filters has been pressed and the page now reflects
    # the narrower scope" was judged MET on a run that never clicked Apply.
    # The rule above covers asserting a control is VISIBLE; it does not
    # cover asserting an action OCCURRED, and that is what got through.
    "Never ask whether something was pressed, clicked, saved or submitted. "
    "A page does not record its own history, and the judge sees one "
    "snapshot of it as it is NOW -- so a question about the past is not "
    "answerable and a yes is a guess. Ask for the consequence instead: not "
    '"Apply was pressed" but "the header names the chosen region", not '
    '"the order was saved" but "the order id appears in the list".'
)

_REPLAN_SYSTEM = (
    'Return a JSON object: {"hints": [...], "assertion_doubt": ...}, and no '
    "other keys.\n"
    'Each hint is {"index": <int>, "hint": "<one sentence or null>", '
    '"why": "<one line>"}. The index is the milestone the sentence steers '
    "and must name one in the payload's milestones list; any other number "
    "is refused.\n"
    "You are AMENDING the operator's sentence, not replacing it. Start from "
    "the authored hint, keep its words and its verb, and change only what "
    "the page in front of you requires: the real label a control carries, a "
    "step the page interposes, an order the layout forces. If the page "
    "requires no amendment, return null.\n"
    # The rewrite that worked, from the same run whose other two hints
    # defeated the milestones. It kept the vocabulary and added DOM facts.
    'Worked example. Authored: "commit a division in the Consensus '
    'Workbench". The page puts the commit buttons below the fold, one per '
    'division row, behind a confirmation. Amended: "Scroll down in the '
    "Consensus Workbench to the division rows and click the first 'Commit "
    "division' button; if a modal opens, click '(Demo: Approve)'.\" The "
    "verb and the vocabulary survive; only the DOM facts are new.\n"
    "A hint is therefore ONE instruction to an agent driving this app right "
    "now, 200 characters or fewer, and it reads as a COMMAND: a verb and a "
    "control. A hint that DESCRIBES the page is refused and dropped -- "
    '"The cards show Approved" is a report, not an instruction, and an '
    "agent handed one does nothing at all. Never say a milestone passed, "
    "and never name a control the payload lists as dead -- it has already "
    "been proven not to work. Never put an email address, a password or any "
    "credential in a hint or in a why: the payload carries none, so there "
    "is none to repeat.\n"
    # Measured: the first look read true_on_arrival as "skip these", wrote
    # "no action needed for this milestone", and the run proved nothing.
    "true_on_arrival lists milestones that were ALREADY true when the run "
    "landed. That is not permission to skip them -- it is the opposite. A "
    "milestone true on arrival is the one most at risk of passing without "
    "the run demonstrating anything, so steer the action it names. Never "
    "write a hint saying there is nothing to do: a milestone that needs no "
    "action is null.\n"
    # The STEPS scar in _PLANNER_SYSTEM: guidance written for a page nothing
    # has seen competes with the milestones instead of serving them.
    'null -- not "" -- means "keep the sentence the operator wrote", and '
    "that is the RIGHT answer for any milestone whose page you have not "
    "seen. A landing page is not the later pages.\n"
    "In boundary and distress the payload names steer_index. Rewrite THAT "
    "milestone whenever its sentence no longer fits the page in front of "
    "you. Rewrite a LATER one only when this page already shows what that "
    "milestone will need -- a control, a section or a path you can see "
    "right now. If you are guessing at a page you have not loaded, its hint "
    "is null. Never rewrite a milestone before steer_index. If you rewrite "
    "a later milestone, steer_index must be in the list too, even when its "
    "hint is null. When steer_index is null there is no next milestone: "
    "return no hints.\n"
    "A refused hint is dropped and the operator's sentence stands, so a "
    "guess spends the rescue and changes nothing.\n"
    '"assertion_doubt" is for ONE case: the judged assertion cannot be '
    "answered by looking at the page. The judge sees a single snapshot as it "
    "is NOW, so a question about whether something WAS pressed, saved or "
    "submitted has no evidence either way and a yes is a guess. Say so in "
    "one line, or null.\n"
    'In mode "distress" you may first answer '
    '{"tool": "check", "args": {"assertion": {...}}} to test a hypothesis, '
    "at most twice, with kind text_visible, text_absent or infer. "
    "text_visible searches the whole page; infer asks only about the part "
    'that is on screen. Then answer {"tool": "finish", "hints": [...], '
    '"assertion_doubt": ...}.'
)


class VendorDown(Exception):
    """Jev stayed on 429 or 503 after both retries. There is no other model."""


def _jev_model() -> str:
    raw = os.environ.get("TYPESAFE_MODEL", "").strip()
    # The old TypeSafe slug. OpenRouter bills the same model under the alias.
    if not raw or raw == "jev-latest":
        return _JEV_MODEL
    return raw


def _open(transport):
    # Transport means a test double. Use the Client bound at import so the
    # autouse guard, which replaces httpx.Client, does not refuse that host.
    if transport is not None:
        return _HTTPXClient(transport=transport, timeout=30.0)
    return httpx.Client(timeout=30.0)


def _checked_choice(body: dict, answers: dict, name: str) -> dict:
    criteria = body["questions"][name].get("criteria") or {}
    if not isinstance(criteria, dict):
        raise ValueError(f"{name} criteria must be a map of keys")
    if not isinstance(answers, dict) or name not in answers:
        raise ValueError(f"vendor answer is missing {name!r}")
    answer = answers[name]
    if not isinstance(answer, dict) or "choice" not in answer:
        raise ValueError(f"vendor answer {name!r} has no choice")
    choice = answer["choice"]
    if choice not in criteria:
        raise ValueError(f"{name} choice {choice!r} is not a criteria key")
    return answer


def _envelope(payload) -> str:
    try:
        choice = payload["choices"][0]
        content = choice["message"]["content"]
    except (KeyError, IndexError, TypeError) as exc:
        raise ValueError("model response envelope is malformed") from exc
    if not isinstance(content, str):
        raise ValueError("model response envelope is malformed")
    # "length" means the answer is incomplete by definition. Measured: a
    # reasoning model that spends its whole budget thinking returns a 200
    # with EMPTY content, and without this the caller reads "content is not
    # JSON" and goes looking at the parser.
    if choice.get("finish_reason") == "length":
        raise ValueError(
            f"model reply was truncated at the token cap ({len(content)} "
            "chars of content)",
        )
    return content


def _text_from_response(payload) -> str:
    return _text_field(_envelope(payload))


def _text_field(content: str) -> str:
    try:
        parsed = json.loads(content)
    except json.JSONDecodeError as exc:
        raise ValueError("model content is not JSON") from exc
    text = parsed.get("text") if isinstance(parsed, dict) else None
    if not isinstance(text, str):
        # Name what arrived. "missing a text string" alone sends you reading
        # the parser when the fault is almost always the system prompt.
        got = sorted(parsed)[:6] if isinstance(parsed, dict) else type(parsed)
        raise ValueError(f"model JSON is missing a text string; got {got}")
    return text


class JevClient:
    def __init__(self, transport=None):
        self._transport = transport

    def choose(self, body: dict) -> dict:
        model = _jev_model()
        payload = dict(body)
        payload["model"] = model
        token = os.environ.get("OPENROUTER_API_KEY", "")
        headers = {"Authorization": f"Bearer {token}"}
        started = time.perf_counter()
        with _open(self._transport) as client:
            response = self._post(client, _JEV_URL, payload, headers)
        latency_ms = int((time.perf_counter() - started) * 1000)
        try:
            data = response.json()
        except json.JSONDecodeError as exc:
            raise ValueError("vendor response is not JSON") from exc
        if not isinstance(data, dict) or "answers" not in data:
            raise ValueError("vendor response envelope is malformed")
        operation = _checked_choice(body, data["answers"], "operation")
        op = operation["choice"]
        target = None
        if op in _TARGET_OPS:
            key = f"{op.lower()}_target"
            target = _checked_choice(body, data["answers"], key)["choice"]
        return {
            "operation": op,
            "target": target,
            "confidence": operation["confidence"],
            "latency_ms": latency_ms,
            "usage": data.get("usage") or {},
        }

    def _post(self, client, url: str, payload: dict, headers: dict):
        response = None
        for attempt in range(3):
            response = client.post(url, json=payload, headers=headers)
            if response.status_code not in _RETRY:
                response.raise_for_status()
                return response
            if attempt < len(_BACKOFF):
                # Sync backoff the brief requires: 0.5s then 1s. Tests stub sleep.
                time.sleep(_BACKOFF[attempt])
                continue
            break
        status = response.status_code if response is not None else 0
        raise VendorDown(f"Jev status {status} after retries")


class TextClient:
    def __init__(self, transport=None):
        self._transport = transport

    def complete(self, system: str, user: str) -> str:
        return _text_field(self._content(system, user))

    def complete_json(self, system: str, user: str) -> dict:
        """For an answer that is a structure, not a sentence."""
        content = self._content(system, user)
        try:
            parsed = json.loads(content)
        except json.JSONDecodeError as exc:
            raise ValueError("model content is not JSON") from exc
        if not isinstance(parsed, dict):
            raise ValueError("model JSON is not an object")
        return parsed

    def _content(self, system: str, user: str) -> str:
        token = os.environ.get("OPENROUTER_API_KEY", "")
        payload = {
            "model": _TEXT_MODEL,
            "response_format": {"type": "json_object"},
            # Measured 2026-10-07 against the real replan payload: this is a
            # REASONING model and nothing bounded it. One call spent 6366 of
            # 6647 completion tokens on 27350 characters of chain-of-thought
            # to rewrite four hints, and took 112.6 SECONDS. Disabled, the
            # same payload answers in 4.9s with the same 886-char result.
            # Every slow stretch in a run traced to a TextClient call -- the
            # brief included, which predates the replanner.
            #
            # Budgets do not work here, only the flag: `effort: low` came
            # back with 1501 reasoning tokens and `reasoning.max_tokens:
            # 256` with 1199, both ignored and both with EMPTY content.
            "reasoning": {"enabled": False},
            # A runaway guard, not a budget. max_tokens ALONE was measured as
            # actively harmful -- at 700 the reasoning ate it all and content
            # came back empty -- so this sits far above any real answer
            # (a replan reply is ~220 tokens, a milestone draft ~2000).
            "max_tokens": _TEXT_MAX_TOKENS,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
        }
        headers = {"Authorization": f"Bearer {token}"}
        with _open(self._transport) as client:
            response = client.post(_TEXT_URL, json=payload, headers=headers)
        response.raise_for_status()
        return _envelope(response.json())


class Planner:
    def __init__(self, transport=None, client: TextClient | None = None):
        if client is None:
            client = TextClient(transport=transport)
        self._text = client

    def brief(self, goal: str, ui_md: str) -> str:
        return self._text.complete(_PLANNER_SYSTEM, f"Goal: {goal}\n\n{ui_md}")

    def replan(self, user: str) -> dict:
        """The caller serialises the payload so it can account for the bytes.

        text_bytes is one of the numbers the lab exists to produce, and it
        must count what was actually sent.
        """
        return self._text.complete_json(_REPLAN_SYSTEM, user)

    def milestones(self, goal: str, ui_md: str) -> list:
        """Draft the checklist, then refuse anything the runner cannot use.

        A draft that reaches the form malformed is worse than no draft: the
        operator edits it into shape without knowing which parts were the
        model's invention and which were required.
        """
        raw = self._text.complete_json(
            _DRAFT_SYSTEM, f"Goal: {goal}\n\n{ui_md}",
        )
        drafted = raw.get("milestones") if isinstance(raw, dict) else None
        if not isinstance(drafted, list) or not drafted:
            raise ValueError("model JSON has no milestones list")
        cleaned = []
        for index, one in enumerate(drafted):
            if not isinstance(one, dict):
                raise ValueError("a milestone is not an object")
            assertion = one.get("assertion")
            if not isinstance(assertion, dict) or not assertion.get("kind"):
                raise ValueError("a milestone has no assertion kind")
            said = str(one.get("description") or f"step {index + 1}")
            before = one.get("before")
            cleaned.append({
                "id": str(one.get("id") or f"m{index + 1}"),
                "description": said,
                # The description doubles as the instruction: one sentence
                # the operator writes once and both nodes read.
                "hint": str(one.get("hint") or said),
                "assertion": assertion,
                "before": before if isinstance(before, list) else [],
            })
        return cleaned
