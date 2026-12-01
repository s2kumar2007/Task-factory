from pathlib import Path

import main as cli
from src.analyzer import run_preflight
from src.sandbox import Sandbox

BOX = Sandbox(mode="local")
SHOP_REPO = Path(__file__).resolve().parents[1] / "repos" / "sample-shop-api"


def test_preflight_passes_on_sample_repo():
    res = run_preflight(str(SHOP_REPO), box=BOX)
    assert res.ok
    assert res.usable_modules >= 5
    names = {c.name: c.passed for c in res.checks}
    assert names["language_python"] and names["tests_found"] and names["baseline_tests"]


def test_preflight_rejects_non_python_repo(tmp_path):
    (tmp_path / "index.js").write_text("console.log(1);\n", encoding="utf-8")
    res = run_preflight(str(tmp_path), box=BOX)
    assert not res.ok
    failed = [c for c in res.checks if not c.passed]
    assert failed[0].name == "language_python"


def test_preflight_rejects_repo_without_tests(tmp_path):
    (tmp_path / "app.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
    res = run_preflight(str(tmp_path), box=BOX)
    assert not res.ok
    failed = [c for c in res.checks if not c.passed]
    assert failed[0].name == "tests_found"


def test_preflight_cli_command(capsys):
    assert cli.main(["preflight", "--repo", "repos/text-utils"]) == 0
    out = capsys.readouterr().out
    assert "[PASS]" in out and "baseline_tests" in out


def test_generate_stops_cleanly_on_preflight_failure(tmp_path, capsys):
    (tmp_path / "app.py").write_text("def f(): return 1\n", encoding="utf-8")
    rc = cli.main(["generate", "--repo", str(tmp_path), "--n", "1"])
    assert rc == 1
    assert "preflight failed" in capsys.readouterr().err
