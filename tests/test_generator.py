from pathlib import Path

import pytest

from src.analyzer import analyze_repo
from src.generator import (CATEGORIES_A, TEST_PRELUDE, Plan, build_prompt_a, estimate_difficulty, finalize_test_code,
                           generate_track_a, make_task_id, plan_track_a, resolve_imported_modules)
from src.llm import LLMClient
from src.sandbox import Sandbox

REPO = Path(__file__).resolve().parents[1] / "repos" / "sample-shop-api"
BOX = Sandbox(mode="local")
MOCK = LLMClient("mock", "mock-clean")


@pytest.fixture(scope="module")
def index():
    return analyze_repo(REPO, BOX)


def test_plan_is_seeded_distinct_and_respects_n(index):
    a, b = plan_track_a(index, MOCK, 10, 42), plan_track_a(index, MOCK, 10, 42)
    assert [p.slot for p in a] == [p.slot for p in b]
    assert len({p.slot for p in a}) == 10
    assert [p.slot for p in a] != [p.slot for p in plan_track_a(index, MOCK, 10, 7)]
    assert all(p.category in CATEGORIES_A for p in a)


def test_excluded_modules_are_never_planned(index):
    pruned = index.model_copy(deep=True)
    for m in pruned.modules:
        m.excluded = m.path == "shop/cart.py"
    assert not any(p.module_path == "shop/cart.py" for p in plan_track_a(pruned, MOCK, 50, 1))


def test_generated_candidates_are_complete_and_deterministic(index):
    first = generate_track_a(index, MOCK, REPO, 14, 42)
    second = generate_track_a(index, MOCK, REPO, 14, 42)
    assert len(first) == 14 and all(o.candidate and not o.error for o in first)
    assert [o.candidate.solution_patch for o in first] == [o.candidate.solution_patch for o in second]
    for o in first:
        c = o.candidate
        assert c.task_id == make_task_id("A", c.slot, 42) and c.target_files
        assert c.test_code.startswith(TEST_PRELUDE) and "diff --git" in c.solution_patch
        assert c.prompt_md.startswith("# ")


def test_solution_patches_apply_cleanly(index):
    for o in generate_track_a(index, MOCK, REPO, 14, 42):
        with BOX.workspace(REPO) as work:
            res = BOX.apply_patch(work, o.candidate.solution_patch)
            assert res.ok, (o.task_id, res.stderr)


def test_new_names_appear_in_prompts(index):
    for o in generate_track_a(index, MOCK, REPO, 14, 42):
        if o.slot == "pricing:new-helper":
            assert "format_cents(amount_cents: int) -> str" in o.candidate.prompt_md


def test_finalize_is_idempotent():
    once = finalize_test_code("def test_x():\n    pass\n")
    assert finalize_test_code(once) == once and once.count("def require(") == 1


def test_difficulty_spreads_over_all_levels(index):
    levels = {estimate_difficulty(o.candidate.solution_patch, o.candidate.test_code).value
              for o in generate_track_a(index, MOCK, REPO, 14, 42)}
    assert levels == {"easy", "medium", "hard"}


def test_bad_llm_json_becomes_error_outcome(index, monkeypatch):
    monkeypatch.setattr(MOCK.provider, "complete_json", lambda *a, **k: {"prompt_md": "too short"})
    outcomes = generate_track_a(index, MOCK, REPO, 2, 42)
    assert all(o.candidate is None and "schema validation failed" in o.error for o in outcomes)


def test_solution_files_produces_patch_that_passes_gate2(index, monkeypatch):
    from src.validators import Validator

    old = (REPO / "shop" / "pricing.py").read_text(encoding="utf-8")
    new = old.rstrip("\n") + "\n\ndef double_cents(x: int) -> int:\n    return x * 2\n"
    reply = {
        "prompt_md": "Implement `double_cents(x: int) -> int` in shop/pricing.py returning twice `x`.",
        "solution_files": {"shop/pricing.py": new},
        "test_code": (
            "from shop import pricing\n\n"
            "def test_double_cents():\n"
            "    fn = require(pricing, 'double_cents')\n"
            "    assert must_run(fn, 25) == 50\n"
        ),
    }
    monkeypatch.setattr(MOCK.provider, "complete_json", lambda *a, **k: reply)
    outcomes = generate_track_a(index, MOCK, REPO, 1, 42)
    assert len(outcomes) == 1 and outcomes[0].candidate is not None
    cand = outcomes[0].candidate
    assert "diff --git a/shop/pricing.py b/shop/pricing.py" in cand.solution_patch
    v = Validator(REPO, BOX)
    assert v.gate1(cand).passed
    assert v.gate2(cand).passed


def test_malformed_diff_falls_back_or_is_rejected(index, monkeypatch):
    bad_reply = {
        "prompt_md": "Implement `double_cents(x: int) -> int` in shop/pricing.py returning twice `x`.",
        "solution_patch": "not a unified diff at all",
        "test_code": "def test_x():\n    assert True\n",
    }
    monkeypatch.setattr(MOCK.provider, "complete_json", lambda *a, **k: bad_reply)
    outcomes = generate_track_a(index, MOCK, REPO, 1, 42)
    assert outcomes[0].candidate is None and "solution_patch" in outcomes[0].error

    old = (REPO / "shop" / "pricing.py").read_text(encoding="utf-8")
    new = old.rstrip("\n") + "\n\ndef triple_cents(x: int) -> int:\n    return x * 3\n"
    fallback_reply = {
        "prompt_md": "Implement `triple_cents(x: int) -> int` in shop/pricing.py returning thrice `x`.",
        "solution_patch": "--- a/shop/pricing.py\n+++ b/shop/pricing.py\n@@ -1,1 +1,1 @@\n-nonexistent\n+broken\n",
        "solution_files": {"shop/pricing.py": new},
        "test_code": "def test_triple_cents():\n    assert True\n",
    }
    monkeypatch.setattr(MOCK.provider, "complete_json", lambda *a, **k: fallback_reply)
    outcomes = generate_track_a(index, MOCK, REPO, 1, 42)
    assert outcomes[0].candidate is not None
    assert "def triple_cents" in outcomes[0].candidate.solution_patch


@pytest.mark.parametrize("bad_path", ["../evil.py", "/etc/passwd", "tests/test_evil.py"])
def test_solution_files_rejects_outside_repo_and_tests_paths(index, monkeypatch, bad_path):
    reply = {
        "prompt_md": "Implement `helper()` in shop/pricing.py with deterministic output.",
        "solution_files": {bad_path: "x = 1\n"},
        "test_code": "def test_x():\n    assert True\n",
    }
    monkeypatch.setattr(MOCK.provider, "complete_json", lambda *a, **k: reply)
    outcomes = generate_track_a(index, MOCK, REPO, 1, 42)
    assert outcomes[0].candidate is None and "forbidden path" in outcomes[0].error


def test_build_prompt_a_includes_imports_and_related_tests(index):
    imported = [m.path for m in resolve_imported_modules(index, "shop/cart.py")]
    assert "shop/models.py" in imported
    plan = Plan("cart:new-helper", "shop/cart.py", "new-helper")
    prompt = build_prompt_a(index, plan, REPO, [])
    assert "Directly imported module `shop/models.py`" in prompt
    assert "Related existing tests for `shop/cart.py` (names only):" in prompt
    assert "test_" in prompt


def test_build_prompt_a_truncates_extra_context_while_keeping_target(index):
    plan = Plan("cart:new-helper", "shop/cart.py", "new-helper")
    target_src = (REPO / "shop" / "cart.py").read_text(encoding="utf-8")
    cap = len(target_src) + 600
    prompt = build_prompt_a(index, plan, REPO, [], max_prompt_chars=cap)
    assert len(prompt) <= cap
    assert "[truncated]" in prompt
    assert target_src in prompt


def test_solution_patch_rejects_tests_path(index, monkeypatch):
    reply = {
        "prompt_md": "Implement `helper()` in shop/pricing.py with deterministic output.",
        "solution_patch": "diff --git a/tests/test_pricing.py b/tests/test_pricing.py\n--- a/tests/test_pricing.py\n+++ b/tests/test_pricing.py\n@@ -1 +1,2 @@\n x = 1\n+y = 2\n",
        "test_code": "def test_x():\n    assert True\n",
    }
    monkeypatch.setattr(MOCK.provider, "complete_json", lambda *a, **k: reply)
    outcomes = generate_track_a(index, MOCK, REPO, 1, 42)
    assert outcomes[0].candidate is None and "forbidden path" in outcomes[0].error


def test_build_prompt_a_includes_imports_and_related_tests(index):
    imported = [m.path for m in resolve_imported_modules(index, "shop/cart.py")]
    assert "shop/models.py" in imported
    plan = Plan("cart:new-helper", "shop/cart.py", "new-helper")
    prompt = build_prompt_a(index, plan, REPO, [])
    assert "Directly imported module `shop/models.py`" in prompt
    assert "Related existing tests for `shop/cart.py` (names only):" in prompt
    assert "test_" in prompt


def test_build_prompt_a_truncates_extra_context_while_keeping_target(index):
    plan = Plan("cart:new-helper", "shop/cart.py", "new-helper")
    target_src = (REPO / "shop" / "cart.py").read_text(encoding="utf-8")
    cap = len(target_src) + 600
    prompt = build_prompt_a(index, plan, REPO, [], max_prompt_chars=cap)
    assert len(prompt) <= cap
    assert "[truncated]" in prompt
    assert target_src in prompt
