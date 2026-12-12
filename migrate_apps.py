"""Reshape one app and its test cases into the parent/child form.

`lift` is pure so the rule can be tested without touching the operator's
real files; `main` is the thin part that reads and writes them.

Run once:  .venv/Scripts/python migrate_apps.py aurora-dev
"""

import json
import sys
from collections import Counter
from pathlib import Path

import store
from app import APP_KEYS, DEFAULT_KEYS

ROOT = Path(__file__).resolve().parent


def _agreed(cases: dict, key: str):
    """The value the test cases mostly carry, or None if none do."""
    seen = Counter(
        json.dumps(body[key], sort_keys=True)
        for body in cases.values() if key in body
    )
    if not seen:
        return None
    return json.loads(seen.most_common(1)[0][0])


def lift(app_body: dict, cases: dict) -> tuple[dict, dict]:
    """Pull the duplicated app facts up; leave only what differs below."""
    lifted = {
        key: value for key, value in app_body.items()
        if key in APP_KEYS or key == "name"
    }
    # Value slots become names: no value is ever stored (spec 4).
    actors = app_body.get("actors")
    if isinstance(actors, dict):
        lifted["actors"] = sorted(actors)
    elif not isinstance(actors, list):
        lifted["actors"] = ["user_a"]
    # Nothing in the old shape records either of these.
    lifted.setdefault("entrypoint", "/")
    lifted.setdefault("identifier_label", "Email")

    held = app_body.get("defaults")
    defaults = dict(held) if isinstance(held, dict) else {}
    for key in DEFAULT_KEYS:
        if key in defaults:
            continue
        found = _agreed(cases, key)
        if found is not None:
            defaults[key] = found
    lifted["defaults"] = defaults

    trimmed = {}
    for name, body in cases.items():
        one = {
            key: value for key, value in body.items()
            if key not in ("actors", "bindings", "environment")
        }
        one["app"] = str(body.get("environment") or body.get("app") or "")
        for key, value in defaults.items():
            if key in one and one[key] == value:
                del one[key]
        trimmed[name] = one
    return lifted, trimmed


def _read(path: Path) -> dict:
    with open(path, encoding="utf-8") as handle:
        return json.loads(handle.read())


def _write(path: Path, body: dict) -> None:
    # Same scrub as every other write. A list of actor names is not a
    # secret and without_creds keeps it; a password key does not survive.
    store._write(path, store.without_creds(body))


def main() -> int:
    if len(sys.argv) != 2:
        print("usage: migrate_apps.py <app-name>")
        return 2
    name = sys.argv[1]
    app_path = ROOT / "apps" / f"{name}.json"
    if not app_path.is_file():
        print(f"no app file at {app_path}")
        return 1
    cases = {}
    for path in sorted((ROOT / "configs").glob("*.json")):
        body = _read(path)
        if (body.get("environment") or body.get("app")) == name:
            cases[path.stem] = body
    if not cases:
        print(f"no test cases name {name}")
        return 1
    lifted, trimmed = lift(_read(app_path), cases)
    _write(app_path, lifted)
    for case_name, body in trimmed.items():
        _write(ROOT / "configs" / f"{case_name}.json", body)
    print(f"lifted {name}: {len(trimmed)} test cases, "
          f"{len(lifted['defaults'])} defaults")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
