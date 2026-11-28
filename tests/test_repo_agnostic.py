from pathlib import Path

import pytest

import main as cli
from src.analyzer import analyze_repo, check_no_hardcoding, detect_test_dir
from src.generator import estimate_difficulty, generate_track_a
from src.llm import LLMClient
from src.sandbox import Sandbox
from src.validators import Validator

TEXT_REPO = Path(__file__).resolve().parents[1] / "repos" / "text-utils"
BOX = Sandbox(mode="local")


def test_analyze_src_layout_repo():
    index = analyze_repo(TEXT_REPO, BOX)
    assert index.packages == ["text_utils"]
    assert index.test_dir == "tests"
    assert index.baseline is not None and index.baseline.ok
    assert index.baseline.passed == 22
    modules = {m.module for m in index.modules}
    assert {"text_utils.slug", "text_utils.wrap", "text_utils.stats"}.issubset(modules)


def test_detect_test_dir_variants(tmp_path):
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "mod.py").write_text("def f(): return 1\n", encoding="utf-8")
    (tmp_path / "test").mkdir()
    (tmp_path / "test" / "test_mod.py").write_text("def test_f(): assert True\n", encoding="utf-8")
    assert detect_test_dir(tmp_path) == "test"


def test_generate_and_validate_on_second_repo(monkeypatch):
    index = analyze_repo(TEXT_REPO, BOX)
    target = TEXT_REPO / "src" / "text_utils" / "slug.py"
    old = target.read_text(encoding="utf-8")
    new = old.rstrip("\n") + '\n\n\ndef truncate_slug(text: str, max_len: int = 20) -> str:\n    """Return a slug truncated cleanly at word boundaries."""\n    s = slugify(text)\n    return s[:max_len].rstrip("-")\n'
    bundle = {
        "prompt_md": "Add `truncate_slug(text: str, max_len: int = 20) -> str` to `src/text_utils/slug.py` returning `slugify(text)[:max_len].rstrip('-')`.",
        "solution_files": {"src/text_utils/slug.py": new},
        "test_code": (
            "from text_utils import slug\n\n"
            "def test_truncate_slug():\n"
            "    fn = require(slug, 'truncate_slug')\n"
            "    assert must_run(fn, 'Hello World Example', 11) == 'hello-world'\n"
            "    assert must_run(fn, 'Hello World Example', 12) == 'hello-world'\n"
            "    assert len(must_run(fn, ' '.join(['word'] * 10))) <= 20\n"
            "    assert must_run(fn, 'a ' * 15) == 'a-a-a-a-a-a-a-a-a-a'\n"
        ),
    }
    client = LLMClient("mock", "mock-clean")
    monkeypatch.setattr(client, "supported_slots", lambda track: None)
    monkeypatch.setattr(client.provider, "complete_json", lambda *a, **k: bundle)
    outcomes = generate_track_a(index, client, TEXT_REPO, 1, 42)
    assert len(outcomes) == 1 and outcomes[0].candidate is not None
    cand = outcomes[0].candidate
    assert estimate_difficulty(cand.solution_patch, cand.test_code, packages=index.packages).value in {"easy", "medium", "hard"}
    res = Validator(TEXT_REPO, BOX).validate_all(cand)
    assert res.passed, [(g.name, g.detail) for g in res.gates]


def test_cli_repo_flag_overrides_settings(monkeypatch, tmp_path):
    called = {}
    for cmd in ("analyze", "generate", "validate", "eval", "run-all"):
        def fake_handler(args, settings, _cmd=cmd):
            called[_cmd] = settings.repo
            return 0
        monkeypatch.setitem(cli.COMMANDS, cmd, fake_handler)

    for cmd, extra in [
        ("analyze", []),
        ("generate", ["--n", "1"]),
        ("validate", ["--task", str(tmp_path)]),
        ("eval", ["--models", "mock-weak"]),
        ("run-all", ["--seed", "42"]),
    ]:
        rc = cli.main([cmd, "--repo", "repos/text-utils", *extra])
        assert rc == 0
        assert called[cmd] == "repos/text-utils"


def test_no_hardcoding_in_src():
    assert check_no_hardcoding() == []
    assert cli.main(["check-hardcoding"]) == 0
