"""Lift the duplicated app facts up, and keep only what differs.

The three Aurora scenarios agree on seven harness knobs and disagree on
max_steps. After this, a knob in a scenario file means it differs.
"""

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from migrate_apps import _write, lift  # noqa: E402

SECRET = "password-kept-9f3c"

OLD_APP = {
    "name": "aurora-dev",
    "actors": {"user_a": {"email": "", "password": ""}},
    "app_url": "https://aurora.example.test",
    "login_path": "/login",
    "ui_md": "the notes",
}


def _case(start: str, steps: int, tags: list) -> dict:
    return {
        "start_path": start, "goal": "g", "test_data": "", "actor": "user_a",
        "actors": {"user_a": {"email": "", "password": ""}},
        "bindings": {}, "k": 8, "text_trim": 6000, "max_steps": steps,
        "per_milestone_steps": 12, "no_effect_limit": 6, "gate_steps": 8,
        "settle_ms": 8000, "headed": False, "environment": "aurora-dev",
        "tags": tags, "milestones": [{"id": "m1"}],
    }


CASES = {
    "aurora-supply": _case("/supply", 60, ["supply"]),
    "aurora-planner-filters": _case("/planner", 50, ["planner"]),
    "aurora-demand-fake-commit": _case("/demand", 50, ["demand"]),
}


def test_actor_value_slots_collapse_to_names():
    lifted, _ = lift(OLD_APP, CASES)
    assert lifted["actors"] == ["user_a"]


def test_the_agreed_knobs_become_app_defaults():
    lifted, _ = lift(OLD_APP, CASES)
    found = lifted["defaults"]
    assert found["k"] == 8
    assert found["settle_ms"] == 8000
    assert found["headed"] is False
    # The majority value wins where they disagree.
    assert found["max_steps"] == 50


def test_only_the_knob_that_differs_survives_on_a_case():
    _, cases = lift(OLD_APP, CASES)
    supply = cases["aurora-supply"]
    assert supply["max_steps"] == 60
    for inherited in ("k", "text_trim", "settle_ms", "per_milestone_steps",
                      "no_effect_limit", "gate_steps", "headed"):
        assert inherited not in supply


def test_a_case_agreeing_with_every_default_keeps_none_of_them():
    _, cases = lift(OLD_APP, CASES)
    planner = cases["aurora-planner-filters"]
    for inherited in ("k", "max_steps", "settle_ms", "headed"):
        assert inherited not in planner


def test_the_vestigial_keys_and_the_old_word_are_gone():
    _, cases = lift(OLD_APP, CASES)
    for body in cases.values():
        assert "actors" not in body
        assert "bindings" not in body
        assert "environment" not in body
        assert body["app"] == "aurora-dev"


def test_what_a_test_case_owns_survives():
    _, cases = lift(OLD_APP, CASES)
    supply = cases["aurora-supply"]
    assert supply["start_path"] == "/supply"
    assert supply["goal"] == "g"
    assert supply["actor"] == "user_a"
    assert supply["tags"] == ["supply"]
    assert supply["milestones"] == [{"id": "m1"}]


def test_the_entrypoint_defaults_to_root_when_unknowable():
    """Nothing in the old files records where login lands you."""
    lifted, _ = lift(OLD_APP, CASES)
    assert lifted["entrypoint"] == "/"


def test_the_identifier_label_defaults_to_email():
    lifted, _ = lift(OLD_APP, CASES)
    assert lifted["identifier_label"] == "Email"


def test_lift_does_not_mutate_its_inputs():
    lift(OLD_APP, CASES)
    assert "defaults" not in OLD_APP
    assert "bindings" in CASES["aurora-supply"]


def test_a_migration_write_is_scrubbed_and_keeps_actor_names(tmp_path):
    dest = tmp_path / "lifted.json"
    _write(dest, {
        "name": "aurora-dev",
        "actors": ["user_a", "user_b"],
        "nested": {"password": SECRET},
    })
    raw = dest.read_text(encoding="utf-8")
    leaked = SECRET in raw
    assert not leaked
    assert json.loads(raw)["actors"] == ["user_a", "user_b"]


def test_a_second_lift_keeps_the_defaults_already_on_the_app():
    lifted, cases = lift(OLD_APP, CASES)
    original = dict(lifted["defaults"])
    again, again_cases = lift(lifted, cases)
    assert again["defaults"] == original
    assert again["defaults"]["max_steps"] == 50
    assert again_cases["aurora-supply"]["max_steps"] == 60
