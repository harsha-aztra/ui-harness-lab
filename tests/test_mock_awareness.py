"""A judge that cannot tell mock from real passes milestones on fake data.

The app declares its own convention in the UI notes -- a ribbon, a Demo pill,
a footnote -- the planner folds that into the brief's AVOID section, and this
carries AVOID to the adjudicator. Nothing here knows what a ribbon is.
"""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from runner import adjudicator_payload, avoid_lines  # noqa: E402

BRIEF = (
    "STEPS:\n"
    "1. CLICK the Supply nav link.\n"
    "2. TYPE_TEXT the new quantity.\n"
    "ROUTES:\n"
    "/supply -- the supply workspace, reached from the left nav.\n"
    "/supply/planning -- mock, nothing here is wired.\n"
    "AVOID: the Release to ERP button, which the notes call dead.\n"
    "Panels carrying a mock-ribbon on /planner show synthetic numbers.\n"
    "/demand/cold-start has no ribbon at all and its data is still fake.\n"
)


def test_avoid_is_lifted_out_of_the_brief():
    said = avoid_lines(BRIEF)
    assert "Release to ERP" in said
    assert "mock-ribbon" in said
    assert "no ribbon at all" in said
    # The other two sections stay behind -- the judge does not need steps.
    assert "CLICK the Supply nav link" not in said
    assert "the supply workspace" not in said


def test_a_later_label_closes_avoid():
    said = avoid_lines(
        "AVOID: the dead button.\nSTEPS:\n1. CLICK something.\n"
    )
    assert "dead button" in said
    assert "CLICK something" not in said


def test_a_brief_with_no_labels_yields_nothing():
    assert avoid_lines("just some prose about the app") == ""
    assert avoid_lines("") == ""
    assert avoid_lines(None) == ""


def test_avoid_is_capped():
    said = avoid_lines("AVOID: " + ("x" * 5000), cap=120)
    assert len(said) == 120


def test_the_adjudicator_is_told_which_surfaces_are_mock():
    payload = adjudicator_payload(
        "extract", {"kind": "infer"}, 0, None, avoid_lines(BRIEF),
    )
    assert "mock-ribbon" in payload["state"]["avoid"]
    said = payload["questions"]["operation"]["instructions"].lower()
    assert "mock" in said
    assert "not met" in said


def test_avoid_is_optional_so_the_gate_agent_is_unaffected():
    payload = adjudicator_payload("extract", {"kind": "infer"}, 0)
    assert "avoid" not in payload["state"]
    said = payload["questions"]["operation"]["instructions"].lower()
    assert "mock" not in said
