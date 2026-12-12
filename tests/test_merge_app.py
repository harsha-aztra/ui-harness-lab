"""Inheritance, sparse override, and the shape the gate reads.

Ten of a scenario file's eighteen keys used to be duplicated app facts.
They live on the app now, so a knob in a scenario means something: it
differs. The merge is what makes that true at run time.
"""

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import app as module  # noqa: E402
import runner  # noqa: E402
import store  # noqa: E402

APP = "zz-merge-app"
PASSWORD = "password-a"


def _app() -> dict:
    return {
        "name": APP,
        "app_url": "https://app.test",
        "login_path": "/login",
        "entrypoint": "/home",
        "ui_md": "the notes",
        "actors": ["user_a", "user_b"],
        "identifier_label": "Work email",
        "defaults": {
            "k": 8, "text_trim": 6000, "max_steps": 50,
            "per_milestone_steps": 12, "no_effect_limit": 6,
            "gate_steps": 8, "settle_ms": 8000, "headed": False,
        },
    }


@pytest.fixture(autouse=True)
def seeded():
    store.save_app(APP, _app())
    path = store.ROOT / "apps" / f"{APP}.json"
    try:
        yield
    finally:
        path.unlink(missing_ok=True)


def test_a_test_case_inherits_the_app_it_names():
    merged = module._merge_app({"app": APP, "goal": "g"})
    assert merged["app_url"] == "https://app.test"
    assert merged["login_path"] == "/login"
    assert merged["ui_md"] == "the notes"
    assert merged["identifier_label"] == "Work email"
    assert merged["k"] == 8
    assert merged["settle_ms"] == 8000
    assert merged["max_steps"] == 50


def test_no_start_path_means_the_apps_entrypoint():
    merged = module._merge_app({"app": APP, "goal": "g"})
    assert merged["start_path"] == "/home"


def test_a_named_start_path_wins():
    merged = module._merge_app(
        {"app": APP, "goal": "g", "start_path": "/supply"},
    )
    assert merged["start_path"] == "/supply"


def test_a_sparse_override_wins_and_the_rest_inherit():
    merged = module._merge_app({"app": APP, "goal": "g", "max_steps": 60})
    assert merged["max_steps"] == 60
    assert merged["k"] == 8
    assert merged["per_milestone_steps"] == 12


def test_a_falsy_override_still_wins():
    """`headed: false` and `no_effect_limit: 0` are values, not absences."""
    merged = module._merge_app(
        {"app": APP, "goal": "g", "no_effect_limit": 0, "headed": True},
    )
    assert merged["no_effect_limit"] == 0
    assert merged["headed"] is True


def test_the_payload_is_not_mutated():
    spec = {"app": APP, "goal": "g"}
    module._merge_app(spec)
    assert "app_url" not in spec
    assert "k" not in spec


def test_an_unknown_app_raises_keyerror():
    with pytest.raises(KeyError):
        module._merge_app({"app": "zz-no-such-app", "goal": "g"})


def test_the_old_environment_spelling_inherits_the_same_as_app():
    """Selection reads store.app_of, which accepts either spelling.

    _merge_app must resolve the same name selection did, or a config still
    spelled `environment` is listed and counted as belonging to this app,
    but merges as a bare, un-inherited spec -- no app_url, no k, no
    entrypoint, and no KeyError to say why.
    """
    merged = module._merge_app({"environment": APP, "goal": "g"})
    assert merged["app_url"] == "https://app.test"
    assert merged["k"] == 8
    assert merged["start_path"] == "/home"


def test_an_unknown_environment_spelling_also_raises_keyerror():
    """A selected-but-un-inheritable row is the failure mode this guards.

    Only the raise prevents a config from being listed, tagged and queued
    into a batch while pointing at no app at all.
    """
    with pytest.raises(KeyError):
        module._merge_app({"environment": "zz-no-such-app", "goal": "g"})


def test_credentials_become_the_actors_dict_the_gate_reads():
    saved = store.load_app(APP)
    assert saved["actors"] == ["user_a", "user_b"]
    merged = module._merge_app({"app": APP, "goal": "g", "actor": "user_a"})
    filled = module._with_credentials(
        merged, {"user_a": {"email": "a@example.test",
                            "password": PASSWORD}},
    )
    # Names from the app, values from the request.
    assert sorted(filled["actors"]) == ["user_a", "user_b"]
    assert filled["actors"]["user_a"]["password"] == PASSWORD
    # An actor nobody supplied is present but blank, never missing --
    # _actors_for_gate indexes it and _gate_fill reads both keys.
    assert filled["actors"]["user_b"] == {"email": "", "password": ""}


def test_credentials_are_optional_and_yield_blanks():
    merged = module._merge_app({"app": APP, "goal": "g"})
    filled = module._with_credentials(merged, None)
    assert filled["actors"]["user_a"] == {"email": "", "password": ""}


def test_an_unknown_actor_in_the_payload_is_dropped():
    """The app decides which actors exist; a request cannot invent one."""
    merged = module._merge_app({"app": APP, "goal": "g"})
    filled = module._with_credentials(
        merged, {"user_z": {"email": "z@example.test", "password": "x"}},
    )
    assert "user_z" not in filled["actors"]


def test_a_missing_actor_defaults_to_the_apps_first_name():
    """The gate will see this actor. The panel must read the same spec."""
    merged = module._merge_app({"app": APP, "goal": "g"})
    assert merged["actor"] == "user_a"
    filled = module._with_credentials(merged, None)
    assert runner._actors_for_gate(filled) == module._actors_needed(
        merged, merged["actors"],
    )


def test_a_named_actor_is_kept():
    merged = module._merge_app(
        {"app": APP, "goal": "g", "actor": "user_b"},
    )
    assert merged["actor"] == "user_b"


def test_an_empty_app_actor_list_does_not_invent_one():
    name = "zz-merge-empty"
    store.save_app(name, {"name": name, "actors": []})
    path = store.ROOT / "apps" / f"{name}.json"
    try:
        merged = module._merge_app({"app": name, "goal": "g"})
        assert "actor" not in merged
    finally:
        path.unlink(missing_ok=True)


def test_a_stale_actors_dict_does_not_hide_the_app_names():
    stale = {"user_a": {"email": "a@example.test", "password": PASSWORD}}
    spec = {"app": APP, "goal": "g", "actors": stale}
    merged = module._merge_app(spec)
    assert spec["actors"] is stale
    assert merged["actors"] == ["user_a", "user_b"]
    filled = module._with_credentials(merged, None)
    assert sorted(filled["actors"]) == ["user_a", "user_b"]


def test_a_list_of_names_on_the_scenario_still_overrides():
    """The default actor is the first name of that final list."""
    merged = module._merge_app(
        {"app": APP, "goal": "g", "actors": ["user_b"]},
    )
    assert merged["actors"] == ["user_b"]
    assert merged["actor"] == "user_b"


def test_actors_needed_does_not_invent_a_primary():
    """Absence of actor is not 'use the first name'. Merge writes that."""
    assert module._actors_needed({"goal": "g"}, ["user_a", "user_b"]) == []


def test_an_undeclared_switch_is_dropped_after_credentials():
    """prepare indexes storage by switch name. A stranger was never signed in."""
    milestone = {
        "id": "m1",
        "before": [
            {"verb": "reload"},
            {"verb": "switch_actor", "actor": "user_b"},
            {"verb": "switch_actor", "actor": "user_zz"},
        ],
    }
    merged = module._merge_app({
        "app": APP, "goal": "g", "milestones": [milestone],
    })
    filled = module._with_credentials(merged, None)
    cleaned = module._drop_undeclared_switches(filled)
    before = cleaned["milestones"][0]["before"]
    assert before == [
        {"verb": "reload"},
        {"verb": "switch_actor", "actor": "user_b"},
    ]
    # The saved milestone is what a later edit still shows.
    assert milestone["before"][2]["actor"] == "user_zz"
    # The drop is correct, but silent to the evidence: a cross-actor
    # handoff the run never performed must still name the actor somewhere
    # on disk, or a false MET carries no trace of why the handoff was
    # skipped.
    assert cleaned["dropped_switches"] == ["user_zz"]


def test_a_clean_spec_carries_no_dropped_switches():
    milestone = {
        "id": "m1",
        "before": [{"verb": "switch_actor", "actor": "user_b"}],
    }
    merged = module._merge_app({
        "app": APP, "goal": "g", "milestones": [milestone],
    })
    filled = module._with_credentials(merged, None)
    cleaned = module._drop_undeclared_switches(filled)
    assert not cleaned.get("dropped_switches")
