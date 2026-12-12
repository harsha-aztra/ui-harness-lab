import copy

from runner import redact


def test_password_a_is_redacted_and_the_other_copy_keeps_it():
    snapshot = {
        "text": "password-a",
        "actions": [{"id": "e1", "label": "password-a", "value": "password-a"}],
    }
    other = copy.deepcopy(snapshot)
    redacted = redact(snapshot, ["", "password-a"])
    assert redacted["text"] == "[redacted]"
    assert redacted["actions"][0]["label"] == "[redacted]"
    assert redacted["actions"][0]["value"] == "[redacted]"
    assert other["text"] == "password-a"
    assert other["actions"][0]["label"] == "password-a"
    assert snapshot["text"] == "password-a"
    assert snapshot["actions"][0]["label"] == "password-a"
    assert snapshot["actions"][0]["value"] == "password-a"


def test_longest_secret_replaces_the_text_once():
    snapshot = {"text": "password-a-extra", "actions": []}
    secrets = ["password-a", "password-a-extra"]
    assert redact(snapshot, secrets)["text"] == "[redacted]"


def test_three_character_secret_stays_in_the_text():
    snapshot = {"text": "abc", "actions": []}
    assert redact(snapshot, ["abc"])["text"] == "abc"


def test_url_and_title_are_redacted():
    """decider_payload ships url and title to the vendor (sec 8.1.1)."""
    snapshot = {
        "url": "http://app.test/users/user_a@example.test/orders",
        "title": "Orders for user_a@example.test",
        "text": "",
        "actions": [],
    }
    redacted = redact(snapshot, ["user_a@example.test"])
    assert "user_a@example.test" not in redacted["url"]
    assert "user_a@example.test" not in redacted["title"]


def test_every_nested_string_is_redacted():
    """Field-by-field scrubbing leaks each time a new field is added."""
    snapshot = {
        "text": "",
        "actions": [{"id": "e1", "placeholder": "password-a"}],
        "page_key": {"email": "password-a"},
        "guards": ["password-a"],
    }
    redacted = redact(snapshot, ["password-a"])
    assert redacted["actions"][0]["placeholder"] == "[redacted]"
    assert redacted["page_key"]["email"] == "[redacted]"
    assert redacted["guards"][0] == "[redacted]"


def test_non_string_values_survive_redaction():
    snapshot = {
        "text": "",
        "actions": [{"id": "e1", "checked": True, "rect": {"x": 4, "y": 0}}],
        "omitted_actions": 0,
    }
    redacted = redact(snapshot, ["password-a"])
    assert redacted["actions"][0]["checked"] is True
    assert redacted["actions"][0]["rect"]["x"] == 4
    assert redacted["omitted_actions"] == 0
