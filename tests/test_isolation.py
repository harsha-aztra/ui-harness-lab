import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_runner_source_has_no_production_backends():
    text = (ROOT / "runner.py").read_text(encoding="utf-8").lower()
    for banned in ("supabase", "google.cloud", "oidc", "cadra-prototype"):
        assert banned not in text


def test_lab_does_not_import_backend_or_frontend():
    for path in ROOT.glob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module:
                assert node.module.split(".")[0] not in {"backend", "frontend"}
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert alias.name.split(".")[0] not in {"backend", "frontend"}
