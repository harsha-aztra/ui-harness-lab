import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest
from playwright.sync_api import sync_playwright

HOST = "127.0.0.1"
PORT = 8767
ROOT = Path(__file__).resolve().parents[2]


def _occupant(port: int) -> str:
    completed = subprocess.run(
        ["netstat", "-ano", "-p", "tcp"],
        capture_output=True,
        text=True,
        check=False,
    )
    holders: list[str] = []
    for line in completed.stdout.splitlines():
        parts = line.split()
        if len(parts) < 5 or "LISTENING" not in line.upper():
            continue
        if not parts[1].endswith(f":{port}"):
            continue
        pid = parts[-1]
        task = subprocess.run(
            ["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
            capture_output=True,
            text=True,
            check=False,
        )
        holders.append(task.stdout.strip() or pid)
    if not holders:
        return f"{HOST}:{port} is already taken"
    return f"{HOST}:{port} is already taken by {'; '.join(holders)}"


def _port_is_free() -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        try:
            sock.bind((HOST, PORT))
        except OSError:
            return False
    return True


def _wait_until_listening(proc: subprocess.Popen[bytes]) -> None:
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(f"corpus exited early: {proc.returncode}")
        try:
            with socket.create_connection((HOST, PORT), timeout=0.2):
                return
        except OSError:
            time.sleep(0.05)
    raise RuntimeError(f"corpus did not listen on {HOST}:{PORT}")


def _wait_for_port() -> None:
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline:
        if _port_is_free():
            return
        message = _occupant(PORT)
        if "taken by" in message:
            print(message)
            pytest.fail(message)
        time.sleep(0.05)
    message = _occupant(PORT)
    print(message)
    pytest.fail(message)


@pytest.fixture(autouse=True)
def corpus_server():
    _wait_for_port()
    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "testapps.server:create_corpus_app",
            "--factory",
            "--host",
            HOST,
            "--port",
            str(PORT),
        ],
        cwd=ROOT,
    )
    try:
        _wait_until_listening(proc)
        yield proc
    finally:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)


def test_slow_navigation_waits_for_the_button():
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            page = browser.new_page()
            page.goto("http://127.0.0.1:8767/slow/", timeout=20000)
            assert page.get_by_role("button", name="Ready").count() == 1
        finally:
            browser.close()
