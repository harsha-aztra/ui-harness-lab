import json
import os

import httpx
import pytest
from clients import _PLANNER_SYSTEM as PLANNER_SYSTEM
from clients import JevClient, Planner, TextClient, VendorDown
from runner import adjudicator_payload, decider_payload

CANNED = {
    "answers": {
        "operation": {
            "choice": "CLICK",
            "probabilities": {"CLICK": 1.0},
            "confidence": 0.91,
        },
        "click_target": {
            "choice": "e3",
            "probabilities": {"e3": 1.0},
            "confidence": 0.9,
        },
    },
    "model": "jev-latest",
    "usage": {"total_tokens": 12},
}


def _click_body():
    return {
        "state": {"page": {"text": "Save"}},
        "questions": {
            "operation": {
                "type": "choice",
                "instructions": {"goal": "create an order"},
                "criteria": {
                    "CLICK": "click",
                    "TYPE_TEXT": "type",
                    "SELECT": "select",
                },
            },
            "click_target": {
                "type": "choice",
                "instructions": "which control",
                "criteria": {"e3": "Save"},
            },
        },
    }


def _client(handler, monkeypatch):
    monkeypatch.delenv("TYPESAFE_MODEL", raising=False)
    return JevClient(transport=httpx.MockTransport(handler))


def test_jev_posts_systemone_and_returns_click(monkeypatch):
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["request"] = request
        return httpx.Response(200, json=CANNED)

    result = _client(handler, monkeypatch).choose(_click_body())
    request = seen["request"]
    posted = json.loads(request.content)
    assert request.url.host == "openrouter.ai"
    assert request.url.path == "/api/v1/systemone"
    assert posted["model"] == "~typesafe/jev-latest"
    assert request.headers["authorization"].startswith("Bearer ")
    assert result["operation"] == "CLICK"
    assert result["target"] == "e3"
    assert result["confidence"] == 0.91
    assert result["usage"] == {"total_tokens": 12}
    assert isinstance(result["latency_ms"], int)


def test_jev_retries_503_then_200(monkeypatch):
    sleeps = []
    monkeypatch.setattr("clients.time.sleep", lambda delay: sleeps.append(delay))
    codes = iter((503, 200))

    def handler(request: httpx.Request) -> httpx.Response:
        code = next(codes)
        if code == 200:
            return httpx.Response(200, json=CANNED)
        return httpx.Response(503, json={"error": "down"})

    result = _client(handler, monkeypatch).choose(_click_body())
    assert result["operation"] == "CLICK"
    assert result["target"] == "e3"
    assert sleeps == [0.5]


def test_three_503s_raise_vendor_down(monkeypatch):
    sleeps = []
    models = []
    monkeypatch.setattr("clients.time.sleep", lambda delay: sleeps.append(delay))

    def handler(request: httpx.Request) -> httpx.Response:
        models.append(json.loads(request.content)["model"])
        return httpx.Response(503, json={"error": "down"})

    client = _client(handler, monkeypatch)
    with pytest.raises(VendorDown):
        client.choose(_click_body())
    assert models == ["~typesafe/jev-latest"] * 3
    assert sleeps == [0.5, 1.0]


def test_429_then_200_retries_once(monkeypatch):
    sleeps = []
    monkeypatch.setattr("clients.time.sleep", lambda delay: sleeps.append(delay))
    codes = iter((429, 200))

    def handler(request: httpx.Request) -> httpx.Response:
        code = next(codes)
        if code == 200:
            return httpx.Response(200, json=CANNED)
        return httpx.Response(429, json={"error": "slow"})

    result = _client(handler, monkeypatch).choose(_click_body())
    assert result["target"] == "e3"
    assert sleeps == [0.5]


def test_choice_outside_criteria_raises(monkeypatch):
    canned = {
        "answers": {
            "operation": {
                "choice": "FLY",
                "probabilities": {"FLY": 1.0},
                "confidence": 0.2,
            },
        },
        "model": "jev-latest",
        "usage": {"total_tokens": 1},
    }

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=canned)

    with pytest.raises(ValueError):
        _client(handler, monkeypatch).choose(_click_body())


def test_firewall_payloads():
    snapshot = {"url": "http://corpus/validation/", "title": "v", "text": "Save", "actions": []}
    decider = decider_payload(
        snapshot, "create an order", "BRIEF_SENTINEL", "open the form", [], {}, 6000,
    )
    assert "BRIEF_SENTINEL" in json.dumps(decider)
    assert "ASSERT_SENTINEL" not in json.dumps(decider)
    adjudicator = adjudicator_payload(
        "Save", {"kind": "text_visible", "text": "ASSERT_SENTINEL"}, 0,
    )
    assert "ASSERT_SENTINEL" in json.dumps(adjudicator)
    assert "BRIEF_SENTINEL" not in json.dumps(adjudicator)


def test_decider_trims_text_and_filters_elements_by_kind():
    actions = [
        {"id": "c1", "kind": "click", "label": "Save"},
        {"id": "f1", "kind": "fill", "label": "Quantity"},
        {"id": "s1", "kind": "select", "label": "Item"},
        {"id": "w1", "kind": "wait", "label": "Wait"},
    ]
    snapshot = {
        "url": "http://corpus/validation/",
        "title": "v",
        "text": "x" * 20,
        "actions": actions,
    }
    memory = [{"action": "CLICK", "effect": "changed", "reason": None}]
    payload = decider_payload(
        snapshot, "create an order", "BRIEF_SENTINEL", "open the form", memory, {"k": 1}, 5,
    )
    assert payload["state"]["page"]["text"] == "xxxxx"
    assert payload["state"]["recent_actions"] is memory
    assert payload["state"]["instructions"]["goal"] == "create an order"
    assert payload["state"]["dead_controls"] == {"k": 1}
    click = payload["questions"]["click_target"]["criteria"]
    typed = payload["questions"]["type_text_target"]["criteria"]
    select = payload["questions"]["select_target"]["criteria"]
    assert set(click) == {"c1"}
    assert set(typed) == {"f1"}
    assert set(select) == {"s1"}
    assert [item["id"] for item in payload["state"]["elements"]["CLICK"]] == ["c1"]
    assert [item["id"] for item in payload["state"]["elements"]["TYPE_TEXT"]] == ["f1"]
    assert [item["id"] for item in payload["state"]["elements"]["SELECT"]] == ["s1"]


def test_adjudicator_state_and_only_verdict_question():
    assertion = {"kind": "text_visible", "text": "ASSERT_SENTINEL"}
    body = adjudicator_payload("Save", assertion, 2)
    assert body["state"] == {"extract": "Save", "assertion": assertion, "streak": 2}
    assert list(body["questions"]) == ["operation"]
    question = body["questions"]["operation"]
    assert question["type"] == "choice"
    assert set(question["criteria"]) == {"MET", "NOT_YET", "CANNOT_TELL"}


def test_text_client_returns_text_and_requests_json(monkeypatch):
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["request"] = request
        content = json.dumps({"text": "3"})
        return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})

    client = TextClient(transport=httpx.MockTransport(handler))
    assert client.complete("sys", "user") == "3"
    request = seen["request"]
    posted = json.loads(request.content)
    assert request.url.host == "openrouter.ai"
    assert request.url.path == "/api/v1/chat/completions"
    assert posted["model"] == "deepseek/deepseek-v4-flash-0731"
    assert posted["response_format"] == {"type": "json_object"}
    assert posted["messages"][0] == {"role": "system", "content": "sys"}
    assert posted["messages"][1] == {"role": "user", "content": "user"}
    assert request.headers["authorization"].startswith("Bearer ")


def test_text_client_turns_reasoning_off_and_caps_the_answer():
    """Measured against OpenRouter on 2026-10-07 with the real replan payload.

    deepseek-v4-flash-0731 is a REASONING model and nothing was bounding it:
    one call spent 6366 of its 6647 completion tokens on 27350 characters of
    chain-of-thought to rewrite four hints, and took 112.6 seconds. The same
    payload with reasoning disabled took 4.9s and returned an 886-character
    answer -- a 23x speedup for an identical result.

    max_tokens alone is the WRONG fix and was measured as such: at 700 the
    reasoning consumed the entire budget, content came back EMPTY with
    finish_reason "length", and the caller got a JSON parse error instead of
    a plan. The cap here is a runaway guard, generous enough that it cannot
    truncate a real answer.

    Reasoning BUDGETS are not reliable on this route: `effort: low` returned
    1501 reasoning tokens and `reasoning.max_tokens: 256` returned 1199 --
    both ignored, both with empty content. Only the on/off flag is honoured.
    """
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["posted"] = json.loads(request.content)
        content = json.dumps({"text": "ok"})
        return httpx.Response(
            200, json={"choices": [{"message": {"content": content}}]},
        )

    client = TextClient(transport=httpx.MockTransport(handler))
    assert client.complete("sys", "user") == "ok"
    posted = seen["posted"]
    assert posted["reasoning"] == {"enabled": False}
    assert posted["max_tokens"] >= 2000


def test_a_truncated_reply_says_so_instead_of_failing_to_parse():
    """finish_reason "length" means the answer is incomplete by definition.

    Without this the caller sees "model content is not JSON" and goes
    looking at the parser, when the fault is that the model never finished.
    """
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"choices": [
            {"message": {"content": ""}, "finish_reason": "length"},
        ]})

    client = TextClient(transport=httpx.MockTransport(handler))
    with pytest.raises(ValueError, match="truncated"):
        client.complete("sys", "user")


def test_text_client_rejects_invalid_json():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"choices": [{"message": {"content": "nope"}}]})

    client = TextClient(transport=httpx.MockTransport(handler))
    with pytest.raises(ValueError):
        client.complete("sys", "user")


def test_text_client_rejects_missing_text():
    def handler(request: httpx.Request) -> httpx.Response:
        content = json.dumps({"value": 1})
        return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})

    client = TextClient(transport=httpx.MockTransport(handler))
    with pytest.raises(ValueError):
        client.complete("sys", "user")


def test_text_client_rejects_a_malformed_envelope():
    payloads = (
        {},
        {"choices": None},
        {"choices": []},
        {"choices": [{}]},
        {"choices": [{"message": None}]},
        {"choices": [{"message": {}}]},
        {"choices": [{"message": {"content": None}}]},
    )
    for payload in payloads:
        def handler(request: httpx.Request, body=payload) -> httpx.Response:
            return httpx.Response(200, json=body)

        client = TextClient(transport=httpx.MockTransport(handler))
        with pytest.raises(ValueError):
            client.complete("sys", "user")


def test_planner_uses_the_fixed_system_text():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["system"] = json.loads(request.content)["messages"][0]["content"]
        content = json.dumps({"text": "1. CLICK Save"})
        return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})

    planner = Planner(transport=httpx.MockTransport(handler))
    assert planner.brief("create an order", "UI.md") == "1. CLICK Save"
    assert seen["system"] == PLANNER_SYSTEM
    # Fixed means the caller's goal and UI.md never reach the system slot.
    assert "create an order" not in seen["system"]
    assert "UI.md" not in seen["system"]
    # And it must state the contract _text_field enforces. Without this the
    # model answers with its own JSON shape and every run dies in the planner.
    assert '"text"' in seen["system"]


def test_model_env_is_not_a_fallback(monkeypatch):
    """TYPESAFE_MODEL selects the only model. A 503 does not switch it."""
    monkeypatch.setenv("TYPESAFE_MODEL", "jev-pinned")
    models = []

    def handler(request: httpx.Request) -> httpx.Response:
        models.append(json.loads(request.content)["model"])
        return httpx.Response(503, json={"error": "down"})

    monkeypatch.setattr("clients.time.sleep", lambda delay: None)
    with pytest.raises(VendorDown):
        JevClient(transport=httpx.MockTransport(handler)).choose(_click_body())
    assert models == ["jev-pinned", "jev-pinned", "jev-pinned"]
    assert os.environ["TYPESAFE_MODEL"] == "jev-pinned"


def test_the_drafter_forbids_asking_whether_an_action_happened():
    """Measured: a drafted milestone read "Apply filters has been pressed
    and the page now reflects the narrower scope", and the adjudicator -- a
    model shown one static snapshot -- said MET on a run that never clicked
    Apply. A page does not record its own history, so that question is not
    answerable, and a yes is a coin toss.

    The existing rule covers a different mistake: asserting a CONTROL is
    visible, which is true before anyone presses it. That is not the same as
    asserting an ACTION occurred, and the second is what got through.
    """
    from clients import _DRAFT_SYSTEM as DRAFT_SYSTEM

    said = DRAFT_SYSTEM.lower()
    # Infer questions are about the page as it is now, not about the past.
    assert "history" in said or "already happened" in said or "past" in said
    for banned in ("pressed", "clicked"):
        assert banned in said, banned
    # And it must still carry the rule it already had.
    assert "effects" in said


def test_the_brief_is_context_and_not_a_sequence():
    """A brief of six CLICK steps was injected verbatim into every decider
    call for a whole run, with nothing marking any of them done. On tick 12
    the agent was still reading "CLICK approve on the Sales Review card" as
    a live instruction, having done it on tick 3 -- which is what the
    cycling between the four lens cards was.

    The milestones already are the sequence: ordered, adjudicated every
    tick, struck off on MET, with milestone_index as the pointer. A second
    sequence written before the run from a static document, that cannot see
    the page and never advances, could only compete with it.

    Widening the step vocabulary to let the planner say SCROLL was the
    wrong fix for the same reason: it reads notes, not the live page, so it
    cannot know what is below the fold on tick 9.
    """
    said = PLANNER_SYSTEM.lower()
    assert "steps:" not in said
    assert "numbered list" not in said


def test_routes_say_what_a_page_is_for_not_merely_that_it_exists():
    """Two paths can share a prefix and do entirely different jobs --
    /supply is the protection view with the only real writes, and
    /supply/planning is a mock. A brief that lists both as supply pages
    sends the agent to spend its budget on the wrong one."""
    said = PLANNER_SYSTEM.lower()
    assert "routes:" in said
    assert "similar" in said or "confuse" in said or "apart" in said
    assert "do there" in said or "can do" in said


class _Recorder:
    def __init__(self, reply):
        self.reply = reply
        self.system = ""
        self.user = ""

    def complete_json(self, system, user):
        self.system, self.user = system, user
        return self.reply


def test_replan_passes_the_payload_through_and_returns_the_object():
    reply = {"hints": [{"index": 0, "hint": "go", "why": "w"}],
             "assertion_doubt": None}
    recorder = _Recorder(reply)
    planner = Planner(client=recorder)
    user = json.dumps({"mode": "boundary"})
    assert planner.replan(user) == reply
    assert recorder.user == user
    # The contract has to be in the system prompt: response_format only
    # forces SOME json_object, so the shape must be stated or the parse
    # downstream reads fields the model never wrote.
    assert "hints" in recorder.system
    assert "assertion_doubt" in recorder.system
    assert "null" in recorder.system
