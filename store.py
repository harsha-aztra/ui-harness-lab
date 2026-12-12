"""Everything the lab keeps on disk: apps, run results, batches.

Split out of app.py deliberately. Both the single-run path and the batch
runner write results, and a filesystem layer is far easier to test when it
does not drag FastAPI and Playwright in with it. Nothing here imports
either.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent
NAME = re.compile(r"^[a-z0-9-]{1,40}$")
RUN_ID = re.compile(r"^[0-9a-f]{8,64}$")
STILL = re.compile(r"^tick-\d{2}\.png$")


def now() -> str:
    return datetime.now(UTC).isoformat()


def _drop_password_keys(value):
    """Every key named password goes, at every depth.

    A well-formed actor entry is rebuilt afterwards, so it still has the
    empty email and password fields the form expects. Everything else loses
    the key outright.
    """
    if isinstance(value, dict):
        return {
            key: _drop_password_keys(item)
            for key, item in value.items()
            if key != "password"
        }
    if isinstance(value, list):
        return [_drop_password_keys(item) for item in value]
    return value


def without_creds(body: dict) -> dict:
    """Keeps its shape and loses its secrets.

    The actor NAMES stay -- the form needs to know which actors a thing uses
    and which fields to ask for -- and the values go. A dict of names is
    rewritten to blank email and password fields. A list of strings is those
    names and is kept: they are not secrets. Any other actors value is
    dropped, because a list of objects can carry a password. Any other
    password key is removed. Server-side, so a hand-written write cannot do
    what the form will not.
    """
    cleaned = _drop_password_keys(body)
    if not isinstance(cleaned, dict):
        return {}
    actors = cleaned.get("actors")
    names = (
        isinstance(actors, list)
        and all(isinstance(item, str) for item in actors)
    )
    if isinstance(actors, dict):
        cleaned["actors"] = {
            name: {"email": "", "password": ""}
            for name in actors
            if isinstance(name, str)
        }
    elif "actors" in cleaned and not names:
        del cleaned["actors"]
    return cleaned


def app_of(body) -> str:
    """Which app a stored body belongs to, under either spelling.

    Results and batches written before the rename carry `environment`.
    They are evidence: readers adapt, files are not rewritten.
    """
    if not isinstance(body, dict):
        return ""
    return str(body.get("app") or body.get("environment") or "")


def _checked(name: str, pattern: re.Pattern = NAME) -> str:
    if not isinstance(name, str) or pattern.fullmatch(name) is None:
        raise ValueError(f"bad name: {name!r}")
    return name


def _write(path: Path, body: dict) -> None:
    """Replace the file whole, so a crash mid-write keeps the previous one.

    Truncating the destination first would leave invalid JSON, and _read
    would skip it. A temp file in the same directory plus os.replace is
    atomic on the same volume. Windows raises PermissionError when a reader
    still has the destination open, so that replace is retried. The wait is
    the lock releasing; fdopen already closed the temp descriptor, and
    closing it again can hit a handle Windows has reused.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(body, indent=2)
    fd, name = tempfile.mkstemp(
        dir=path.parent, prefix=path.name + ".", suffix=".tmp",
    )
    tmp = Path(name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        for attempt in range(8):
            try:
                os.replace(tmp, path)
                return
            except PermissionError:
                if attempt == 7:
                    raise
                time.sleep(0.02)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise


def _read(path: Path) -> dict | None:
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        # A half-written file, or one mid-replace, must not 500 the request.
        return None


def save_app(name: str, body: dict) -> None:
    _write(ROOT / "apps" / f"{_checked(name)}.json", without_creds(body))


def load_app(name: str) -> dict | None:
    if NAME.fullmatch(str(name)) is None:
        return None
    return _read(ROOT / "apps" / f"{name}.json")


def list_apps() -> list[str]:
    folder = ROOT / "apps"
    if not folder.is_dir():
        return []
    return sorted(
        path.stem for path in folder.glob("*.json")
        if NAME.fullmatch(path.stem)
    )


def write_result(run_id: str, body: dict) -> None:
    """Written however the run ended -- complete, unmet, stopped or errored.

    Passed through without_creds the same way save_app is, so even
    a hand-written body carrying an actors block cannot land a credential
    on disk -- it is a no-op on a body without one.
    """
    _write(ROOT / "runs" / _checked(run_id, RUN_ID) / "result.json", without_creds(body))


def read_result(run_id: str) -> dict | None:
    if not isinstance(run_id, str) or RUN_ID.fullmatch(run_id) is None:
        return None
    return _read(ROOT / "runs" / run_id / "result.json")


def list_results(tag=None, scenario=None, limit: int = 50) -> list[dict]:
    """Scans runs/*/result.json.

    Fine at a thousand directories, not at fifty thousand. The ceiling is
    stated rather than pre-solved with an index that may never be needed.
    """
    folder = ROOT / "runs"
    if not folder.is_dir():
        return []
    found = []
    for path in folder.glob("*/result.json"):
        body = _read(path)
        if not isinstance(body, dict):
            continue
        if tag and tag not in (body.get("tags") or []):
            continue
        if scenario and body.get("scenario") != scenario:
            continue
        found.append(body)
    found.sort(key=lambda one: str(one.get("finished") or ""), reverse=True)
    return found[:limit]


def new_batch(batch_id: str, kind: str, label: str,
              scenarios: list[str]) -> dict:
    """Every entry written up front, queued, with a null run id.

    A batch exists because a SET was asked for, not because of how many came
    back: a tag matching one scenario still makes a batch of one.
    """
    return {
        "batch_id": _checked(batch_id, RUN_ID),
        "kind": kind,
        "label": label,
        "started": now(),
        "finished": None,
        "status": "running",
        "runs": [{"scenario": name, "run_id": None, "state": "queued"}
                 for name in scenarios],
    }


def save_batch(batch: dict) -> None:
    """Passed through without_creds like every other write path.

    A batch body has no actors block today, so this is a no-op -- but the
    guarantee stays structural, not a convention a future caller can break.
    """
    path = ROOT / "runs" / "batches" / f"{_checked(batch['batch_id'], RUN_ID)}.json"
    _write(path, without_creds(batch))


def load_batch(batch_id: str) -> dict | None:
    if not isinstance(batch_id, str) or RUN_ID.fullmatch(batch_id) is None:
        return None
    return _read(ROOT / "runs" / "batches" / f"{batch_id}.json")


def list_batches(limit: int = 50) -> list[dict]:
    folder = ROOT / "runs" / "batches"
    if not folder.is_dir():
        return []
    found = [one for one in (_read(path) for path in folder.glob("*.json"))
             if isinstance(one, dict)]
    found.sort(key=lambda one: str(one.get("started") or ""), reverse=True)
    return found[:limit]


def mark_run(batch: dict, scenario: str, run_id, state: str) -> None:
    """First entry for that scenario still queued, else the last match.

    A scenario can legitimately appear twice in one batch -- two tags, one
    run each -- so updating every match would mislabel the other.
    """
    entries = [one for one in batch["runs"] if one["scenario"] == scenario]
    target = next((one for one in entries if one["state"] == "queued"), None)
    if target is None and entries:
        target = entries[-1]
    if target is None:
        return
    target["run_id"] = run_id
    target["state"] = state


def list_configs() -> list[str]:
    folder = ROOT / "configs"
    if not folder.is_dir():
        return []
    return sorted(
        path.stem for path in folder.glob("*.json")
        if NAME.fullmatch(path.stem)
    )


def load_config(name: str) -> dict | None:
    if NAME.fullmatch(str(name)) is None:
        return None
    return _read(ROOT / "configs" / f"{name}.json")
