"""The decider is told which operations exist, not when to choose them.

Measured across several runs: SCROLL offered on all 15 ticks and never
chosen; DONE chosen three times on a run that typed nothing; the same cell
clicked twice; TYPE_TEXT never chosen while a field was offered every tick.
Each of those was fixed one at a time. They are one gap.

Jev answers multiple choice, so it discriminates on the CRITERIA. The
System One guide is explicit: "The rubric should be concrete. Instead of
only saying 'judge urgency,' describe the time requirement, customer impact
and operational consequence for each level." Ours said "Click a control".
"""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from runner import _OP_TEXT, decider_payload  # noqa: E402


def _snapshot(kinds=("click",), scroll=None, viewport=720) -> dict:
    snap = {
        "url": "https://app.test/x", "title": "X", "text": "page text",
        "h": viewport,
        "actions": [{"id": f"e{n}", "kind": k, "label": f"control {n}",
                     "role": "button"} for n, k in enumerate(kinds)],
    }
    if scroll is not None:
        snap["scroll"] = scroll
    return snap


def _payload(**kw):
    return decider_payload(
        _snapshot(**kw), "a goal", "a brief", "a hint", [], {}, 1000,
    )


def test_every_option_says_when_to_choose_it():
    """A one-line label gives the model nothing to discriminate on."""
    for op, text in _OP_TEXT.items():
        assert len(text) > 60, (op, text)


def test_scroll_says_the_list_is_only_what_is_in_view():
    said = _OP_TEXT["SCROLL"].lower()
    assert "in view" in said or "can see" in said or "visible" in said
    # And that it comes before giving up, which is the observed failure.
    assert "before" in said


def test_done_requires_the_outcome_to_be_visible_not_merely_attempted():
    said = _OP_TEXT["DONE"].lower()
    assert "visible" in said or "showing" in said
    assert "steps" in said or "attempt" in said or "performed" in said


def test_blocked_is_the_escape_hatch_and_says_what_to_rule_out_first():
    """The guide: keep a none-of-the-above so the model is not forced into a
    bad match. It must still not be the lazy answer."""
    said = _OP_TEXT["BLOCKED"].lower()
    assert "scroll" in said


def test_type_text_says_a_click_will_not_fill_a_field():
    said = _OP_TEXT["TYPE_TEXT"].lower()
    assert "fill" in said or "value" in said


def test_the_decider_is_told_how_much_page_is_below_the_fold():
    """Scroll was offered on every tick and chosen on none. The snapshot
    carries scroll {y, height}; it never reached the decider, so `SCROLL`
    was an abstract option with no evidence behind it."""
    page = _payload(scroll={"y": 0, "height": 3200})["state"]["page"]
    assert page["scroll"]["below"] == 3200 - 720
    assert page["scroll"]["y"] == 0


def test_a_page_that_does_not_scroll_says_nothing_is_below():
    page = _payload(scroll={"y": 0, "height": 700})["state"]["page"]
    assert page["scroll"]["below"] == 0


def test_scroll_is_absent_when_the_snapshot_has_none():
    """A snapshot without it must not grow a zeroed block that reads as
    'this page does not scroll'."""
    assert "scroll" not in _payload()["state"]["page"]


def test_scroll_is_a_listed_action_not_an_abstraction():
    """Two attempts failed before this one. The decider HAD the criterion
    text and `below: 2480` in the page block, and still chose CLICK on all
    sixteen ticks.

    The state is what it reads: CLICK carried 49 named, labelled candidates
    and SCROLL carried nothing. "A good question gives every answer a clear
    meaning" -- CLICK's meaning was a list of rows, SCROLL's was a noun.
    """
    payload = _payload(kinds=("click", "scroll"))
    elements = payload["state"]["elements"]
    assert "SCROLL" in elements
    assert [one["id"] for one in elements["SCROLL"]] == ["e1"]
    # And it is answerable like any other target.
    assert "e1" in payload["questions"]["scroll_target"]["criteria"]


def test_scroll_is_pruned_when_the_page_does_not_scroll():
    """Today SCROLL is offered even where there is nothing below, which is
    an unanswerable option on every such tick."""
    assert "SCROLL" not in set(
        _payload(kinds=("click",))["questions"]["operation"]["criteria"],
    )


def test_the_scroll_target_is_read_back_from_the_vendor():
    from clients import _TARGET_OPS

    assert "SCROLL" in _TARGET_OPS


def test_the_decider_is_told_what_is_below_the_fold_by_name():
    """"below: 1260" is a fact about pixels. The decider was hunting a
    commit control and three separate runs declined to scroll -- it had no
    way to know that scrolling would find one, because the control was
    discarded before the payload was built."""
    snap = _snapshot(kinds=("click",), scroll={"y": 0, "height": 1980})
    snap["hidden"] = {"count": 31, "items": [
        {"label": "Commit", "where": "below"},
        {"label": "Export", "where": "below"},
    ]}
    page = decider_payload(
        snap, "commit a division", "b", "h", [], {}, 1000,
    )["state"]["page"]
    assert page["hidden"]["count"] == 31
    assert [one["label"] for one in page["hidden"]["items"]] == [
        "Commit", "Export",
    ]


def test_nothing_hidden_adds_nothing_to_the_page_block():
    page = _payload(scroll={"y": 0, "height": 700})["state"]["page"]
    assert "hidden" not in page


def test_the_scroll_criterion_points_at_the_named_list():
    """Naming the hidden controls achieves nothing if the criterion never
    tells the model the list exists."""
    said = _OP_TEXT["SCROLL"].lower()
    assert "page.hidden" in said
    assert "names" in said
    # And that clicking something visible instead is not a substitute.
    assert "instead" in said
