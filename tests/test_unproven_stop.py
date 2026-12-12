"""A run with an unproven milestone must not report itself complete.

Measured on aurora-planner-filters: the agent selected EU-WEST, armed the
filter, and never pressed Apply -- the end-of-run screenshot still shows
"Apply filters (1)" enabled with one pending change, and the header still
reads "All Regions". The milestone "Apply filters has been pressed and the
page now reflects the narrower scope" was judged MET regardless.

`unproven` caught it and recorded it. The stop reason ignored it, so the run
presented as a pass. For a grading harness that is the worst failure mode
there is: a green that nobody has reason to doubt.
"""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from runner import settled_reason  # noqa: E402


def _verdict(name, verdict="MET", unproven=False) -> dict:
    return {"id": name, "verdict": verdict, "unproven": unproven}


def test_every_milestone_proven_is_complete():
    assert settled_reason([_verdict("m1"), _verdict("m2")]) == (
        "scenario_complete"
    )


def test_one_unproven_milestone_downgrades_the_whole_run():
    found = settled_reason([
        _verdict("m1"),
        _verdict("m2"),
        _verdict("m3", unproven=True),
    ])
    assert found == "unproven"


def test_an_unmet_milestone_still_reports_unmet():
    """unmet is the stronger statement and must not be masked."""
    assert settled_reason([
        _verdict("m1", unproven=True),
        _verdict("m2", verdict="NOT_YET"),
    ]) == "unmet"


def test_no_verdicts_is_not_a_pass():
    assert settled_reason([]) == "unmet"


def test_a_missing_unproven_key_is_treated_as_proven():
    """Results written before the flag existed must not all read unproven."""
    assert settled_reason([{"id": "m1", "verdict": "MET"}]) == (
        "scenario_complete"
    )
