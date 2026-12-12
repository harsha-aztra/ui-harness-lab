"""Harness lab process: saved configs and the localhost action trace."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import sys
import uuid
from datetime import UTC, datetime
from pathlib import Path

import store
import uvicorn
from clients import JevClient, Planner, TextClient
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from playwright.async_api import async_playwright
from runner import run_journey

_ROOT = Path(__file__).resolve().parent
_NAME = re.compile(r"^[a-z0-9-]{1,40}$")
_LOG = logging.getLogger("harness-lab")
_ASSETS = (
    "tokens.css",
    "brand/lockup.svg",
    "brand/lockup-invert.svg",
    "brand/mark.svg",
    "brand/mark-small.svg",
)
_KEY_NAMES = ("TYPESAFE_API_KEY", "OPENROUTER_API_KEY")


def _load_lab_env() -> None:
    # Explicit path: do not let dotenv walk up to a parent .env.
    load_dotenv(_ROOT / ".env", override=False)


def _clients() -> dict:
    text = TextClient()
    return {
        "decider": JevClient(),
        "adjudicator": JevClient(),
        "text": text,
        "planner": Planner(client=text),
    }


def _drafter() -> Planner:
    """Seam, so a test can draft without a vendor."""
    return Planner(client=TextClient())


def _secrets(spec: dict) -> list[str]:
    found: list[str] = []
    actors = spec.get("actors") or {}
    if isinstance(actors, dict):
        for actor in actors.values():
            if not isinstance(actor, dict):
                continue
            for field in ("password", "email"):
                value = actor.get(field)
                if isinstance(value, str) and value and value not in found:
                    found.append(value)
    for key in _KEY_NAMES:
        value = os.environ.get(key, "")
        if value and value not in found:
            found.append(value)
    return found


def _redact_text(text: str, secrets: tuple[str, ...]) -> str:
    for secret in secrets:
        text = text.replace(secret, "[redacted]")
    return text


def _walk(value, secrets: tuple[str, ...]):
    if isinstance(value, str):
        return _redact_text(value, secrets)
    if isinstance(value, dict):
        return {key: _walk(item, secrets) for key, item in value.items()}
    if isinstance(value, list):
        return [_walk(item, secrets) for item in value]
    return value


def _scrub(event: dict, secrets: list[str]) -> dict:
    ordered = tuple(sorted(
        (item for item in secrets if item),
        key=len,
        reverse=True,
    ))
    return _walk(event, ordered)


_NO_SUBPROCESS = (
    "This event loop cannot spawn a subprocess, and the Playwright driver is "
    "one. On Windows that means a SelectorEventLoop -- uvicorn chooses one "
    "whenever it supervises a subprocess (--reload, --workers). Start the lab "
    "with `python app.py` and no reload flag."
)


async def _start_playwright():
    """NotImplementedError from deep inside Playwright explains nothing."""
    try:
        return await async_playwright().start()
    except NotImplementedError as err:
        raise RuntimeError(_NO_SUBPROCESS) from err


def _emit_error(emit, err: BaseException) -> None:
    emit({
        "tick": 0,
        "node": "error",
        "payload": {
            "stop_reason": "vendor_error",
            "detail": f"{type(err).__name__}: {err}",
        },
        "ts": datetime.now(UTC).isoformat(),
    })


_FRAME_BACKLOG = 4

# queues and boxes gained an entry per run and lost none. A client attaching
# to an evicted run gets the 404 it already gets for an unknown id.
KEEP_RUNS: int = 20


class _Frames:
    """Newest-frame-wins buffer for the live view.

    Two things used to freeze the canvas. A frame pushed before the socket
    connected was dropped outright -- and Chromium's screencast is
    change-driven, so if the page then sat still while the agent thought,
    nothing replaced it and the operator kept looking at the PREVIOUS run.
    And the queue was unbounded, so a slow socket accumulated stale pictures
    and fell further behind the run it was supposed to be showing.

    A live view wants the newest frame, not every frame. Keep the last one
    for whoever connects next, and drop the oldest when the backlog grows.
    """

    def __init__(self) -> None:
        self.queue: asyncio.Queue = asyncio.Queue()
        self.clients = 0
        self.last: bytes | None = None

    def push(self, data: bytes | None) -> None:
        if data is None:
            self.queue.put_nowait(None)
            return
        self.last = data
        if self.clients < 1:
            return
        while self.queue.qsize() >= _FRAME_BACKLOG:
            try:
                dropped = self.queue.get_nowait()
            except asyncio.QueueEmpty:
                break
            if dropped is None:
                # Never eat the end-of-run sentinel; the socket needs it.
                self.queue.put_nowait(None)
                break
        self.queue.put_nowait(data)


def _verb_ok(item) -> bool:
    if not isinstance(item, dict):
        return False
    verb = item.get("verb")
    return isinstance(verb, str) and bool(verb)


def _milestone_ok(item) -> bool:
    if not isinstance(item, dict):
        return False
    ident = item.get("id")
    if not isinstance(ident, str) or not ident:
        return False
    assertion = item.get("assertion")
    if not isinstance(assertion, dict):
        return False
    kind = assertion.get("kind")
    if not isinstance(kind, str) or not kind:
        return False
    if "before" not in item:
        return True
    before = item["before"]
    if not isinstance(before, list):
        return False
    return all(_verb_ok(step) for step in before)


def _has_milestones(spec: dict) -> bool:
    milestones = spec.get("milestones")
    if not isinstance(milestones, list) or not milestones:
        return False
    return all(_milestone_ok(item) for item in milestones)


def _asset(relative: str) -> FileResponse:
    if relative not in _ASSETS:
        raise HTTPException(status_code=404)
    path = (_ROOT / "static" / relative).resolve()
    root = (_ROOT / "static").resolve()
    if not path.is_relative_to(root) or not path.is_file():
        raise HTTPException(status_code=404)
    return FileResponse(path)


# The app's own fields, and the harness knobs it holds defaults for. Both
# lists are consumed by the UI and by the migration, so they live here
# rather than being spelled out in three places.
APP_KEYS = (
    "app_url", "login_path", "entrypoint", "ui_md", "actors",
    "identifier_label",
)
DEFAULT_KEYS = (
    "k", "text_trim", "max_steps", "per_milestone_steps",
    "no_effect_limit", "gate_steps", "settle_ms", "headed",
)


def _merge_app(spec: dict) -> dict:
    """App details come from the app; the test case keeps the test.

    The test case's own value wins wherever it has one -- that is what
    makes a knob in a scenario file mean "this differs". Presence is the
    test, not truthiness: `headed: false` and `no_effect_limit: 0` are
    values, and `spec.get(key) or default` would silently discard them.

    Returns a NEW dict -- the caller's body is a request payload and must
    not be mutated under it.
    """
    name = store.app_of(spec)
    if not name:
        return dict(spec)
    found = store.load_app(str(name))
    if found is None:
        raise KeyError(str(name))
    merged = dict(spec)
    # A leftover actors dict is credentials, not a name list. Leaving it
    # in place hides the app's names, and the panel and the gate then
    # disagree. A list of names on the scenario still overrides.
    if isinstance(merged.get("actors"), dict):
        del merged["actors"]
    for key in APP_KEYS:
        if found.get(key) is not None and key not in merged:
            merged[key] = found[key]
    defaults = found.get("defaults") or {}
    for key in DEFAULT_KEYS:
        if key in defaults and key not in merged:
            merged[key] = defaults[key]
    # The app's entrypoint is where a test case starts unless it says
    # otherwise. Not a second navigation -- the runner still goes once.
    if "start_path" not in merged and found.get("entrypoint"):
        merged["start_path"] = found["entrypoint"]
    # The gate includes spec["actor"] only when that name is among
    # spec["actors"]. It does not invent a first actor. The default is
    # the first name of the list that survived the merge -- a scenario
    # override, or the app's list when the scenario names none. Set it
    # only when this spec has no actor, and only after that list exists.
    names = merged.get("actors")
    if (
        merged.get("actor") in (None, "")
        and isinstance(names, list)
        and names
        and str(names[0])
    ):
        merged["actor"] = str(names[0])
    return merged


def _with_credentials(spec: dict, credentials) -> dict:
    """Names from the app, values from the request (spec 4.2).

    The gate reads `spec["actors"]` as a dict of name -> {email, password}:
    `_actors_for_gate` indexes it and `_gate_fill` reads both keys. So an
    actor nobody supplied must be present and blank rather than absent.
    Nothing here is ever written: `without_creds` runs on every write path.
    """
    supplied = credentials if isinstance(credentials, dict) else {}
    names = spec.get("actors")
    if not isinstance(names, list):
        names = list(names or [])
    actors = {}
    for name in names:
        one = supplied.get(name)
        one = one if isinstance(one, dict) else {}
        actors[str(name)] = {
            "email": str(one.get("email") or ""),
            "password": str(one.get("password") or ""),
        }
    merged = dict(spec)
    merged["actors"] = actors
    return merged


def _drop_undeclared_switches(spec: dict) -> dict:
    """Drop a switch_actor the merged actors dict will not have signed in.

    prepare indexes sign-in storage by that name and fails when the actor
    was never signed in. The page omits those verbs on a single-run post.
    A batch reloads the saved milestones, so both paths drop them here,
    after that actors dict exists. The caller's milestones stay as saved.

    The drop itself stays silent to the gate -- prepare simply never sees
    the verb -- but it is not silent to the evidence: every name dropped
    is written to spec["dropped_switches"], name-sorted and de-duplicated,
    so a cross-actor handoff the run never performed cannot report MET
    with no trace of why the handoff was skipped.
    """
    actors = spec.get("actors")
    if not isinstance(actors, dict):
        return spec
    milestones = spec.get("milestones")
    if not isinstance(milestones, list):
        return spec
    cleaned = []
    changed = False
    dropped: set[str] = set()
    for milestone in milestones:
        if not isinstance(milestone, dict):
            cleaned.append(milestone)
            continue
        before = milestone.get("before")
        if not isinstance(before, list):
            cleaned.append(milestone)
            continue
        kept = []
        for verb in before:
            undeclared = (
                isinstance(verb, dict)
                and verb.get("verb") == "switch_actor"
                and verb.get("actor") not in actors
            )
            if undeclared:
                changed = True
                dropped.add(str(verb.get("actor")))
                continue
            kept.append(verb)
        if len(kept) == len(before):
            cleaned.append(milestone)
            continue
        changed = True
        one = dict(milestone)
        one["before"] = kept
        cleaned.append(one)
    if not changed:
        return spec
    out = dict(spec)
    out["milestones"] = cleaned
    out["dropped_switches"] = sorted(dropped)
    return out


def _scenarios_for(kind: str, label: str, app: str = "") -> list[str]:
    """Every saved scenario, or every one carrying the tag, name-sorted.

    Sorted so a batch is reproducible: the same tag runs the same order
    twice, which is what makes two batches comparable at all.

    A non-empty app keeps a scenario only when it belongs to that app.
    An empty app keeps every match, which is what callers that omit the
    field still do.
    """
    chosen = []
    for name in sorted(store.list_configs()):
        body = store.load_config(name)
        if not isinstance(body, dict):
            continue
        if app and store.app_of(body) != app:
            continue
        if kind == "all" or label in (body.get("tags") or []):
            chosen.append(name)
    return chosen


def _actors_needed(body: dict, declared) -> list[str]:
    """Which actors this test case's run will sign in as.

    The same rule runner._actors_for_gate applies -- the primary actor plus
    any named by a switch_actor verb -- restricted to the actors the merged
    spec names, so a stale milestone naming a stranger cannot make the panel
    demand a credential for one. It does not invent a primary: `_merge_app`
    already wrote the default actor onto that spec.
    """
    known = [str(name) for name in (declared or [])]
    chosen = []
    primary = body.get("actor")
    if primary in known:
        chosen.append(str(primary))
    for milestone in body.get("milestones") or []:
        for verb in milestone.get("before") or []:
            if verb.get("verb") != "switch_actor":
                continue
            name = verb.get("actor")
            if name in known and name not in chosen:
                chosen.append(str(name))
    return chosen


def _ui_md_stamp(spec: dict) -> dict:
    """Which UI notes a run was graded against.

    The notes live on the app and are read fresh every run, so they evolve
    -- which is the point, since the app under test evolves too. But a
    result otherwise says nothing about WHICH version it used, so a
    regression and an edit to the notes look identical afterwards. The
    hash is the provenance; the length makes a truncation obvious without
    fetching anything.

    An app with no notes stamps an empty hash rather than the hash of an
    empty string, so "never had notes" cannot be mistaken for "the notes
    were lost".
    """
    notes = spec.get("ui_md")
    if not isinstance(notes, str) or not notes:
        return {"ui_md_sha256": "", "ui_md_chars": 0}
    digest = hashlib.sha256(notes.encode("utf-8")).hexdigest()
    return {"ui_md_sha256": digest, "ui_md_chars": len(notes)}


def _import_one(body) -> tuple[str, str]:
    """Validate one incoming test case. Returns (name, why-not).

    Mirrors PUT /configs by hand rather than calling it: that raises on the
    first fault, and a set of twenty should not be lost because the
    nineteenth has a typo.
    """
    if not isinstance(body, dict):
        return "", "not an object"
    raw = body.get("name")
    name = raw.strip() if isinstance(raw, str) else ""
    if _NAME.fullmatch(name) is None:
        return name, "name must be lower-case letters, digits and hyphens"
    named = body.get("app")
    named = named.strip() if isinstance(named, str) else ""
    if not named:
        return name, "no app named"
    milestones = body.get("milestones")
    if not isinstance(milestones, list) or not milestones:
        return name, "no milestones"
    for one in milestones:
        if not isinstance(one, dict):
            return name, "a milestone is not an object"
        assertion = one.get("assertion")
        if not isinstance(assertion, dict) or not assertion.get("kind"):
            return name, "a milestone has no assertion kind"
    return name, ""


def _importable(payload) -> list:
    """One test case, a bare list, or {"testcases": [...]}."""
    if isinstance(payload, dict) and isinstance(
        payload.get("testcases"), list,
    ):
        return payload["testcases"]
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        return [payload]
    return []


def _testcase_rows(app_name: str) -> list[dict]:
    """Each of one app's test cases joined to its newest result.

    A summary, never the test case itself: a config on a real machine may
    still carry a stale actors block, and the page has no use for one.
    Name-sorted for the same reason _scenarios_for is -- the list must not
    reshuffle between reloads.
    """
    parent = store.load_app(app_name) or {}
    rows = []
    for name in store.list_configs():
        body = store.load_config(name)
        if not isinstance(body, dict) or store.app_of(body) != app_name:
            continue
        try:
            merged = _merge_app(body)
        except KeyError:
            merged = body
        names = merged.get("actors")
        if not isinstance(names, list):
            names = parent.get("actors") or []
        found = store.list_results(scenario=name, limit=1)
        last = None
        if found:
            one = found[0]
            verdicts = one.get("verdicts") or []
            last = {
                "run_id": str(one.get("run_id") or ""),
                "finished": str(one.get("finished") or ""),
                "met": sum(1 for row in verdicts
                           if row.get("verdict") == "MET"),
                "total": len(verdicts),
                "stop_reason": str(one.get("stop_reason") or ""),
            }
        rows.append({
            "name": name,
            "app": app_name,
            "tags": [str(tag) for tag in (body.get("tags") or [])],
            "goal": str(body.get("goal") or ""),
            "start_path": str(body.get("start_path") or ""),
            "milestones": len(body.get("milestones") or []),
            "actors_needed": _actors_needed(merged, names),
            # Which knobs this case sets for itself. Task 4 made these
            # sparse; naming them is what makes the sparseness legible.
            "overrides": sorted(key for key in DEFAULT_KEYS if key in body),
            "last": last,
        })
    return rows


def _stop_open_rows(batch: dict) -> None:
    """A cancel stops the row in flight and skips the ones never started."""
    batch["status"] = "stopped"
    for row in batch["runs"]:
        if row["state"] == "running":
            row["state"] = "stopped"
        elif row["state"] == "queued":
            row["state"] = "skipped"


def create_app(runner, corpus_base: str) -> FastAPI:
    _load_lab_env()
    app = FastAPI(title="Harness lab")
    queues: dict[str, asyncio.Queue] = {}
    boxes: dict[str, _Frames] = {}
    tasks: set[asyncio.Task] = set()
    started: list[str] = []
    batch_queues: dict[str, asyncio.Queue] = {}
    batch_tasks: dict[str, asyncio.Task] = {}
    # One browser. _run_batch holds this for the whole batch; start_run
    # takes it around _execute. _execute itself must not acquire it.
    browser_lock = asyncio.Lock()

    def _settle(task: asyncio.Task) -> None:
        tasks.discard(task)
        if task.cancelled():
            return
        err = task.exception()
        if err is not None:
            # Type only. exc_info and str(err) both carry vendor text, and
            # a vendor message can quote a credential.
            _LOG.error(
                "run %s failed: %s",
                getattr(task, "run_id", "?"),
                type(err).__name__,
            )

    async def _execute(
        spec: dict,
        queue: asyncio.Queue,
        secrets: list[str],
        run_id: str,
        frames: _Frames,
    ) -> dict:
        def emit(event: dict) -> None:
            cleaned = _scrub(event, secrets)
            cleaned["run_id"] = run_id
            queue.put_nowait(cleaned)

        started = store.now()
        pw = None
        browser = None
        # run_journey returns stop_reason, verdicts and totals and this used
        # to discard them -- 962 run directories of stills and traces with no
        # record of whether any of them passed.
        result = {"stop_reason": "vendor_error", "verdicts": [], "totals": {}}
        try:
            if runner is run_journey:
                pw = await _start_playwright()
                browser = await pw.chromium.launch(
                    headless=not spec["headed"],
                )
            answered = await runner(spec, browser, _clients(), emit, frames)
            if isinstance(answered, dict):
                result = answered
        except asyncio.CancelledError:
            # CancelledError is a BaseException, so the handler below never
            # sees it. Leaving the default would record a stop as a vendor
            # error. The batch still has to stop, so this is re-raised.
            result = {"stop_reason": "stopped", "verdicts": [], "totals": {}}
            raise
        except Exception as err:
            # The lab exists to watch a loop, so an invisible crash is its
            # worst failure mode. Without this the feed simply stopped: the
            # exception escaped to _settle and the operator saw a run that
            # ended mid-tick with no reason. emit() scrubs the detail, so a
            # vendor message quoting a credential cannot leak through it.
            _emit_error(emit, err)
            raise
        finally:
            # Close stays before the write. A failure here must not skip the
            # file or the sentinel: each call is swallowed on its own, and
            # only the exception type is logged.
            if browser is not None:
                try:
                    await browser.close()
                except (Exception, asyncio.CancelledError) as err:
                    _LOG.error(
                        "browser close failed: %s", type(err).__name__,
                    )
            if pw is not None:
                try:
                    await pw.stop()
                except (Exception, asyncio.CancelledError) as err:
                    _LOG.error(
                        "playwright stop failed: %s", type(err).__name__,
                    )
            # The scenario NAME, never the spec: no actors block exists here,
            # so no credential can reach the file even by accident.
            await asyncio.to_thread(store.write_result, run_id, {
                "run_id": run_id,
                "scenario": spec.get("scenario"),
                "app": spec.get("app"),
                "tags": list(spec.get("tags") or []),
                "batch_id": spec.get("batch_id"),
                "goal": spec.get("goal") or "",
                "started": started,
                "finished": store.now(),
                # A false green is the worst failure mode a grading harness
                # has: the handoff a cross-actor milestone needed never ran,
                # and MET said nothing happened to the contrary.
                "dropped_switches": list(spec.get("dropped_switches") or []),
                # Which path the sign-in took and what it cost. 84s before
                # the first frame was invisible in the evidence until now.
                "gate": result.get("gate") or {},
                **_ui_md_stamp(spec),
                "stop_reason": result.get("stop_reason") or "vendor_error",
                "verdicts": result.get("verdicts") or [],
                "assertion_doubt": result.get("assertion_doubt") or {},
                # Both the authored original and the override, so a replanned
                # run is auditable against the test case as written.
                "hint_override": result.get("hint_override") or {},
                "totals": result.get("totals") or {},
            })
            frames.push(None)
            await queue.put(None)
        return result

    @app.get("/")
    def index() -> FileResponse:
        return FileResponse(_ROOT / "static" / "index.html")

    @app.get("/tokens.css")
    def tokens() -> FileResponse:
        return _asset("tokens.css")

    @app.get("/brand/{name}")
    def brand(name: str) -> FileResponse:
        return _asset(f"brand/{name}")

    @app.get("/static/{asset:path}")
    def static_asset(asset: str) -> FileResponse:
        return _asset(asset)

    @app.post("/milestones")
    async def draft_milestones(request: Request) -> dict:
        """A goal in, a checklist out, for the operator to edit."""
        try:
            body = await request.json()
        except ValueError:
            raise HTTPException(status_code=422) from None
        goal = (body or {}).get("goal") if isinstance(body, dict) else None
        if not isinstance(goal, str) or not goal.strip():
            raise HTTPException(status_code=422)
        ui_md = (body.get("ui_md") or "") if isinstance(body, dict) else ""
        try:
            drafted = await asyncio.to_thread(
                _drafter().milestones, goal.strip(), str(ui_md),
            )
        except ValueError as err:
            raise HTTPException(status_code=502, detail=str(err)) from None
        return {"milestones": drafted}

    @app.get("/results")
    def list_results(
        tag: str | None = None,
        scenario: str | None = None,
        limit: int = 50,
    ) -> dict:
        found = store.list_results(
            tag=tag, scenario=scenario, limit=max(1, min(int(limit), 500)),
        )
        return {"results": found}

    @app.get("/results/{run_id}")
    def get_result(run_id: str) -> JSONResponse:
        body = store.read_result(run_id)
        if body is None:
            raise HTTPException(status_code=404)
        return JSONResponse(body)

    @app.put("/apps/{name}")
    async def put_app(name: str, request: Request) -> dict:
        if _NAME.fullmatch(name) is None:
            raise HTTPException(status_code=422)
        try:
            body = await request.json()
        except ValueError:
            raise HTTPException(status_code=422) from None
        if not isinstance(body, dict):
            raise HTTPException(status_code=422)
        # Request-only (spec 4.2). without_creds would keep the email.
        body.pop("credentials", None)
        await asyncio.to_thread(store.save_app, name, body)
        return {"saved": name}

    @app.get("/apps")
    def list_apps() -> dict:
        return {"names": store.list_apps()}

    @app.get("/apps/{name}")
    def get_app(name: str) -> JSONResponse:
        found = store.load_app(name)
        if found is None:
            raise HTTPException(status_code=404)
        return JSONResponse(found)

    @app.get("/testcases")
    async def list_testcases(app: str = "") -> dict:
        # Reads every config and one result listing apiece: off the loop.
        found = await asyncio.to_thread(_testcase_rows, str(app))
        return {"testcases": found}

    @app.get("/configs")
    def list_configs() -> dict:
        found = sorted(
            path.stem for path in (_ROOT / "configs").glob("*.json")
            if _NAME.fullmatch(path.stem)
        )
        return {"names": found}

    @app.post("/configs/import")
    async def import_configs(request: Request, replace: bool = False) -> dict:
        """Take a set of test cases as JSON, from wherever they were made.

        The author may be working in the app's own repo and cannot write
        into this one, and a skill that writes them should not have to know
        where the lab keeps its files.
        """
        try:
            payload = await request.json()
        except ValueError:
            raise HTTPException(status_code=422) from None
        coming = _importable(payload)
        if not coming:
            raise HTTPException(status_code=422, detail="no test cases")
        saved: list[str] = []
        skipped: list[dict] = []
        for body in coming:
            name, why = _import_one(body)
            if why:
                skipped.append({"name": name, "why": why})
                continue
            found = await asyncio.to_thread(store.load_app, body["app"])
            if found is None:
                skipped.append({
                    "name": name,
                    "why": f"no app named {body['app']!r}",
                })
                continue
            path = _ROOT / "configs" / f"{name}.json"
            if path.is_file() and not replace:
                skipped.append({
                    "name": name,
                    "why": "a test case of that name already exists",
                })
                continue
            spec = {k: v for k, v in body.items() if k != "name"}
            # The same keys PUT /configs strips: vestigial since the app
            # became the parent, and a credential must never reach a file.
            for gone in ("actors", "bindings", "credentials"):
                spec.pop(gone, None)
            text = json.dumps(store.without_creds(spec), indent=2)
            await asyncio.to_thread(
                path.write_text, text, encoding="utf-8",
            )
            saved.append(name)
        return {"saved": saved, "skipped": skipped}

    @app.put("/configs/{name}")
    async def put_config(name: str, request: Request) -> dict:
        if _NAME.fullmatch(name) is None:
            raise HTTPException(status_code=422)
        try:
            spec = await request.json()
        except ValueError:
            raise HTTPException(status_code=422) from None
        if not isinstance(spec, dict):
            raise HTTPException(status_code=422)
        # A saved test case names an app. A body with no app key may still
        # be a self-contained spec: the corpus and older tests post
        # app_url and nothing else. A blank app is not that case. A name
        # that load_app cannot find is refused before the file is written.
        if "app" in spec:
            raw_app = spec.get("app")
            named = raw_app.strip() if isinstance(raw_app, str) else ""
            if not named:
                raise HTTPException(status_code=422)
            found = await asyncio.to_thread(store.load_app, named)
            if found is None:
                raise HTTPException(
                    status_code=422,
                    detail=f"no app named {named!r}",
                )
            spec["app"] = named
        else:
            raw_url = spec.get("app_url")
            if not isinstance(raw_url, str) or not raw_url.strip():
                raise HTTPException(status_code=422)
        # Vestigial since the app became the parent. without_creds keeps
        # the shape and empties the values, which would faithfully write
        # back the very block that made a test case look like it owned a
        # login. A credentials object loses only its password key, so the
        # email would still be written. Delete the keys instead.
        for gone in ("actors", "bindings", "credentials"):
            spec.pop(gone, None)
        text = json.dumps(store.without_creds(spec), indent=2)
        dest = _ROOT / "configs" / f"{name}.json"
        await asyncio.to_thread(
            dest.write_text, text, encoding="utf-8",
        )
        return {"saved": name}

    @app.get("/configs/{name}")
    def get_config(name: str) -> JSONResponse:
        if _NAME.fullmatch(name) is None:
            raise HTTPException(status_code=422)
        dest = _ROOT / "configs" / f"{name}.json"
        if not dest.is_file():
            raise HTTPException(status_code=404)
        text = dest.read_text(encoding="utf-8")
        return JSONResponse(json.loads(text))

    async def _run_batch(batch: dict, credentials, out: asyncio.Queue) -> None:
        """Sequential on purpose.

        Parallel Chromium instances sharing one OpenRouter key, with
        multi-second settle budgets, buys flakiness and rate-limit errors for
        a wall-clock saving nobody is waiting on -- and leaves the Live pane
        with no single thing to show.
        """
        try:
            async with browser_lock:
                total = len(batch["runs"])
                try:
                    for index, row in enumerate(batch["runs"], start=1):
                        name = row["scenario"]
                        # Filesystem. The helper stays synchronous; the await
                        # is the async path, same as start_run.
                        loaded = await asyncio.to_thread(
                            store.load_config, name,
                        )
                        spec = await asyncio.to_thread(
                            _merge_app, loaded or {},
                        )
                        # Names from that scenario's app, values from this
                        # request. Pure memory: nothing here is written.
                        spec = _with_credentials(spec, credentials)
                        spec = _drop_undeclared_switches(spec)
                        spec["scenario"] = name
                        spec["batch_id"] = batch["batch_id"]
                        spec.setdefault("app_url", corpus_base)
                        spec.setdefault("headed", False)
                        run_id = uuid.uuid4().hex
                        queue: asyncio.Queue = asyncio.Queue()
                        frames = _Frames()
                        queues[run_id] = queue
                        boxes[run_id] = frames
                        started.append(run_id)
                        while len(started) > KEEP_RUNS:
                            stale = started.pop(0)
                            queues.pop(stale, None)
                            boxes.pop(stale, None)
                        spec["run_id"] = run_id
                        store.mark_run(batch, name, run_id, "running")
                        await asyncio.to_thread(store.save_batch, batch)
                        out.put_nowait({
                            "event": "scenario_started",
                            "scenario": name,
                            "run_id": run_id,
                            "index": index,
                            "of": total,
                        })
                        try:
                            await _execute(
                                spec, queue, _secrets(spec), run_id, frames,
                            )
                        except Exception:
                            # Already recorded in the run's own result.json by
                            # _execute's finally. One bad scenario must not
                            # take the rest of the batch down with it.
                            pass
                        store.mark_run(batch, name, run_id, "done")
                        await asyncio.to_thread(store.save_batch, batch)
                        done = (
                            await asyncio.to_thread(
                                store.read_result, run_id,
                            ) or {}
                        )
                        verdicts = done.get("verdicts") or []
                        out.put_nowait({
                            "event": "scenario_finished",
                            "run_id": run_id,
                            "stop_reason": done.get("stop_reason"),
                            "met": sum(
                                1 for one in verdicts
                                if one.get("verdict") == "MET"
                            ),
                            "of": len(verdicts),
                            "unproven": sum(
                                1 for one in verdicts if one.get("unproven")
                            ),
                        })
                    batch["status"] = "done"
                except asyncio.CancelledError:
                    # Honest about what actually executed rather than implying
                    # a clean finish: the one in flight is stopped, and
                    # whatever never started stays skipped.
                    _stop_open_rows(batch)
                    raise
                finally:
                    batch["finished"] = store.now()
                    await asyncio.to_thread(store.save_batch, batch)
                    out.put_nowait({
                        "event": "batch_finished",
                        "status": batch["status"],
                    })
                    await out.put(None)
        except asyncio.CancelledError:
            # Still waiting on the lock: the inner handler never ran.
            if batch["status"] in ("done", "stopped"):
                raise
            _stop_open_rows(batch)
            batch["finished"] = store.now()
            await asyncio.to_thread(store.save_batch, batch)
            out.put_nowait({
                "event": "batch_finished",
                "status": "stopped",
            })
            await out.put(None)
            raise

    @app.post("/batches")
    async def start_batch(request: Request) -> dict:
        try:
            body = await request.json()
        except ValueError:
            raise HTTPException(status_code=422) from None
        if not isinstance(body, dict):
            raise HTTPException(status_code=422)
        kind = str(body.get("kind") or "")
        label = str(body.get("label") or "")
        credentials = body.get("credentials")
        if kind not in ("tag", "all"):
            raise HTTPException(status_code=422)
        app_name = str(body.get("app") or "")
        chosen = await asyncio.to_thread(
            _scenarios_for, kind, label, app_name)
        if not chosen:
            raise HTTPException(
                status_code=422,
                detail=f"no scenario matches {label!r}",
            )
        # Before a browser opens. Failing on file four of a twenty-minute
        # batch because it names a deleted app is the worst version.
        for name in chosen:
            loaded = await asyncio.to_thread(store.load_config, name)
            try:
                await asyncio.to_thread(_merge_app, loaded or {})
            except KeyError as missing:
                raise HTTPException(
                    status_code=422,
                    detail=(
                        f"scenario {name!r} names no app "
                        f"{missing.args[0]!r}"
                    ),
                ) from None
        batch = store.new_batch(
            uuid.uuid4().hex[:8], kind, label, chosen,
        )
        await asyncio.to_thread(store.save_batch, batch)
        out: asyncio.Queue = asyncio.Queue()
        batch_queues[batch["batch_id"]] = out
        # A fast batch finishes before the browser opens the stream.
        # Dropping the queue with the task made that lookup 404, so the
        # rail never saw scenario_finished. Unread queues stay until a
        # client consumes the sentinel, capped like runs.
        if len(batch_queues) > KEEP_RUNS:
            oldest = next(
                key for key in batch_queues if key != batch["batch_id"]
            )
            batch_queues.pop(oldest, None)
        task = asyncio.create_task(
            _run_batch(batch, credentials, out),
        )
        batch_tasks[batch["batch_id"]] = task

        def _drop_batch(done: asyncio.Task, held: str = batch["batch_id"]) -> None:
            batch_tasks.pop(held, None)
            if not done.cancelled():
                done.exception()

        task.add_done_callback(_drop_batch)
        return {"batch_id": batch["batch_id"]}

    @app.get("/batches/{batch_id}/events")
    async def batch_events(batch_id: str) -> StreamingResponse:
        out = batch_queues.get(batch_id)
        if out is None:
            raise HTTPException(status_code=404)

        async def gen():
            while True:
                item = await out.get()
                if item is None:
                    batch_queues.pop(batch_id, None)
                    break
                yield f"data: {json.dumps(item)}\n\n"

        return StreamingResponse(gen(), media_type="text/event-stream")

    @app.post("/batches/{batch_id}/stop")
    async def stop_batch(batch_id: str) -> dict:
        task = batch_tasks.get(batch_id)
        if task is None:
            raise HTTPException(status_code=404)
        task.cancel()
        return {"stopping": batch_id}

    @app.get("/batches")
    def list_batches() -> dict:
        return {"batches": store.list_batches()}

    @app.get("/batches/{batch_id}")
    def get_batch(batch_id: str) -> JSONResponse:
        found = store.load_batch(batch_id)
        if found is None:
            raise HTTPException(status_code=404)
        return JSONResponse(found)

    @app.post("/runs")
    async def start_run(request: Request) -> dict:
        spec = await request.json()
        credentials = None
        if isinstance(spec, dict):
            credentials = spec.pop("credentials", None)
            # Neither name nor a self-contained url. A blank app is not a
            # name; drop it so merge does not look up whitespace. A real
            # app still merges below, including the 422 when it is missing.
            raw_app = spec.get("app")
            if isinstance(raw_app, str) and not raw_app.strip():
                spec.pop("app", None)
                raw_app = None
            named = raw_app.strip() if isinstance(raw_app, str) else ""
            raw_url = spec.get("app_url")
            has_url = isinstance(raw_url, str) and bool(raw_url.strip())
            if not named and not has_url:
                raise HTTPException(status_code=422)
        try:
            merged = (
                await asyncio.to_thread(_merge_app, spec)
                if isinstance(spec, dict) else spec
            )
        except KeyError as missing:
            raise HTTPException(
                status_code=422,
                detail=f"no app named {missing.args[0]!r}",
            ) from None
        if isinstance(merged, dict):
            merged = _with_credentials(merged, credentials)
            merged = _drop_undeclared_switches(merged)
        spec = merged
        if not isinstance(spec, dict) or not _has_milestones(spec):
            raise HTTPException(status_code=422)
        run_id = uuid.uuid4().hex
        queue: asyncio.Queue = asyncio.Queue()
        frames = _Frames()
        queues[run_id] = queue
        boxes[run_id] = frames
        started.append(run_id)
        while len(started) > KEEP_RUNS:
            stale = started.pop(0)
            queues.pop(stale, None)
            boxes.pop(stale, None)
        stored = dict(spec)
        stored.setdefault("app_url", corpus_base)
        stored.setdefault("headed", False)
        stored["run_id"] = run_id
        secrets = _secrets(stored)

        async def _one_browser() -> None:
            async with browser_lock:
                await _execute(stored, queue, secrets, run_id, frames)

        task = asyncio.create_task(_one_browser())
        # _settle reads this; without it every failure logs "run ? failed".
        task.run_id = run_id
        tasks.add(task)
        task.add_done_callback(_settle)
        return {"run_id": run_id}

    @app.get("/runs/{run_id}/events")
    async def events(run_id: str) -> StreamingResponse:
        queue = queues.get(run_id)
        if queue is None:
            raise HTTPException(status_code=404)

        async def gen():
            while True:
                item = await queue.get()
                if item is None:
                    break
                yield f"data: {json.dumps(item)}\n\n"

        return StreamingResponse(gen(), media_type="text/event-stream")

    @app.get("/runs/{run_id}/stills")
    def list_stills(run_id: str) -> dict:
        if store.RUN_ID.fullmatch(run_id) is None:
            raise HTTPException(status_code=404)
        runs_root = (store.ROOT / "runs").resolve()
        folder = (runs_root / run_id).resolve()
        if (
            not folder.is_dir()
            or folder.name != run_id
            or not folder.is_relative_to(runs_root)
        ):
            raise HTTPException(status_code=404)
        return {"stills": sorted(
            path.name for path in folder.glob("tick-*.png")
            if store.STILL.fullmatch(path.name)
        )}

    @app.get("/runs/{run_id}/stills/{name}")
    def get_still(run_id: str, name: str) -> FileResponse:
        # Both halves checked against a pattern, the same shape of guard
        # _asset already applies: a run id that is hex, a name that is a
        # still and nothing else. The resolved file stays inside this run.
        if store.RUN_ID.fullmatch(run_id) is None:
            raise HTTPException(status_code=404)
        if store.STILL.fullmatch(name) is None:
            raise HTTPException(status_code=404)
        runs_root = (store.ROOT / "runs").resolve()
        run_dir = (runs_root / run_id).resolve()
        path = (run_dir / name).resolve()
        if (
            run_dir.name != run_id
            or not run_dir.is_relative_to(runs_root)
            or not path.is_relative_to(run_dir)
            or not path.is_file()
        ):
            raise HTTPException(status_code=404)
        return FileResponse(path)

    @app.websocket("/runs/{run_id}/screencast")
    async def screencast(websocket: WebSocket, run_id: str) -> None:
        frames = boxes.get(run_id)
        await websocket.accept()
        if frames is None:
            await websocket.close(code=1008)
            return
        frames.clients += 1
        try:
            # Hand over whatever is already on screen. Without this the pane
            # stays blank until the page next repaints, which can be a long
            # way into a run -- or never, if it is already where it stops.
            if frames.last is not None:
                await websocket.send_bytes(frames.last)
            while True:
                item = await frames.queue.get()
                if item is None:
                    break
                await websocket.send_bytes(item)
        except WebSocketDisconnect:
            return
        finally:
            frames.clients -= 1

    return app


def lab_app() -> FastAPI:
    """Import-string entry point, needed because --reload re-imports."""
    return create_app(run_journey, "http://127.0.0.1:8767")


def main() -> None:
    _load_lab_env()
    host = "127.0.0.1"
    argv = sys.argv[1:]
    if "--host" in argv:
        index = argv.index("--host")
        if index + 1 >= len(argv):
            raise SystemExit("refusing host other than 127.0.0.1")
        host = argv[index + 1]
    if host != "127.0.0.1":
        raise SystemExit("refusing host other than 127.0.0.1")
    # No --reload. uvicorn picks the event loop with
    # `asyncio_loop_factory(use_subprocess=...)`, and on Windows any mode that
    # supervises a subprocess (--reload, --workers) gets a SelectorEventLoop,
    # which raises NotImplementedError from _make_subprocess_transport. The
    # Playwright driver IS a subprocess, so reload and this lab cannot coexist
    # here. Restart the process after editing; see _start_playwright.
    if "--reload" in argv:
        raise SystemExit(
            "--reload cannot work with Playwright on Windows: uvicorn uses a "
            "SelectorEventLoop whenever it supervises a subprocess, and the "
            "Playwright driver needs subprocess support. Restart instead."
        )
    uvicorn.run(
        lab_app(),
        host="127.0.0.1",
        port=8765,
    )


if __name__ == "__main__":
    main()
