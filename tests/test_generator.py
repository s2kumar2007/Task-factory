from pathlib import Path

import pytest

from src.analyzer import analyze_repo
from src.generator import (CATEGORIES_A, TEST_PRELUDE, estimate_difficulty, finalize_test_code, generate_track_a,
                           make_task_id, plan_track_a)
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
