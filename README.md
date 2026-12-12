# Harness lab

From this folder, start the lab through `main()`. It binds
127.0.0.1 and port 8765.

```text
.venv\Scripts\python app.py
```

**Restart the lab after editing any lab module.** The process keeps what it
imported at boot, so a fixed traceback still reports the **old** message at
the **old** line numbers — Python prints the new file's source at those stale
offsets, which makes the fix look like it did nothing and produces nonsense
frames (a `class` statement shown as a call site).

There is no `--reload`, and it is not an oversight. uvicorn picks the event
loop with `asyncio_loop_factory(use_subprocess=...)`; on Windows any mode
that supervises a subprocess — `--reload`, `--workers` — gets a
`SelectorEventLoop`, whose `_make_subprocess_transport` raises
`NotImplementedError`. The Playwright driver is a subprocess, so reload and
this lab cannot coexist here. Passing `--reload` exits with that explanation.

Corpus, second terminal:

```text
.venv\Scripts\python -m uvicorn `
  testapps.server:create_corpus_app --factory `
  --host 127.0.0.1 --port 8767
```

Copy `.env.example` to `.env` and fill
`OPENROUTER_API_KEY`. Jev is billed on that key through OpenRouter's
System One endpoint (`~typesafe/jev-latest`). Pytest stays green without
the key.

## Setup

```text
py -m venv .venv
.venv\Scripts\pip install -r requirements.txt
.venv\Scripts\python -m playwright install chromium
```
