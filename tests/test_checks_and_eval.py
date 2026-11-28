from dataclasses import replace
from pathlib import Path

import pytest

from src.analyzer import analyze_repo
from src.evaluator import evaluate, relevant_files, solve_task, summarize
from src.generator import finalize_test_code, generate_track_a, generate_track_b
from src.llm import LLMClient
from src.pipeline import run_generation
from src.sandbox import Sandbox, make_diff
from src.schemas import ValidationSettings, load_settings
from src.validators import Validator, added_lines, symbols, used_names

REPO = Path(__file__).resolve().parents[1] / "repos" / "sample-shop-api"
BOX = Sandbox(mode="local", timeout_sec=10)
CLEAN = LLMClient("mock", "mock-clean")
V = Validator(REPO, BOX, ValidationSettings())


@pytest.fixture(scope="module")
def index():
    return analyze_repo(REPO, BOX)


@pytest.fixture(scope="module")
def cands(index):
    return {o.slot: o.candidate for o in generate_track_a(index, CLEAN, REPO, 14, 42) + generate_track_b(index, CLEAN, REPO, 20, 42)}


# -- flakiness
def test_stable_task_is_not_flaky(cands):
    assert V.flakiness(cands["pricing:new-helper"]).passed


def test_flaky_results_are_detected(cands, monkeypatch):
    from src.sandbox import PytestResult
    calls = iter([True, False, True])

    def fake(task, apply_solution):
        ok = next(calls)
        return PytestResult(0 if ok else 1, False, 1 if ok else 0, 0 if ok else 1, 0, [], {"t::x": "passed" if ok else "failed"}, "", "", 0.1, "local"), ""

    monkeypatch.setattr(V, "_run_test_task", fake)
    result = V.flakiness(cands["pricing:new-helper"])
    assert not result.passed and "flaky" in result.detail


# -- mutation score
def test_strong_tests_kill_most_mutants(cands):
    result = V.mutation_score(cands["pricing:validation"])
    assert result.passed and result.score >= 0.5


def test_weak_tests_get_a_low_score_and_list_survivors(cands):
    weak = replace(cands["pricing:validation"], test_code=finalize_test_code(
        "from shop import pricing\n\n\ndef test_weak():\n    with pytest.raises(ValueError):\n        pricing.calculate_tax(-1)\n"))
    result = V.mutation_score(weak)
    assert not result.passed and result.score < 0.5 and "survived" in result.detail


def test_task_without_mutable_code_is_not_penalised(cands):
    result = V.mutation_score(cands["cart:new-helper"])
    assert result.passed and result.score is None


def test_added_lines_helper():
    patch = make_diff("a.py", "x = 1\ny = 2\n", "x = 1\nz = 5\ny = 2\n")
    assert added_lines(patch) == {"a.py": {2}}


# -- interface check
def test_interface_check_requires_new_names_in_prompt(cands):
    good = cands["pricing:new-helper"]
    assert V.interface_check(good).passed
    hidden = replace(good, prompt_md=good.prompt_md.replace("format_cents", "the helper"))
    result = V.interface_check(hidden)
    assert not result.passed and "format_cents" in result.detail


def test_bug_fix_tasks_introduce_no_new_names(cands):
    assert V.interface_check(next(c for s, c in cands.items() if c.track == "B")).passed


def test_symbol_helpers():
    assert {"f", "a", "K", "C", "x"} <= symbols("K = 1\ndef f(a):\n    pass\nclass C:\n    x: int = 0\n")
    assert {"foo", "bar", "baz", "name"} <= used_names("def t():\n    foo.bar(baz=1)\n    require(o, 'name')\n")


def test_validate_all_stops_at_first_failure(cands):
    broken = replace(cands["pricing:new-helper"], test_code=finalize_test_code("def test_x():\n    assert True\n"))
    assert [g.name for g in V.validate_all(broken).gates] == ["gate1"]
    assert [g.name for g in V.validate_all(cands["pricing:new-helper"]).gates] == ["gate1", "gate2", "gate3", "flaky", "mutation", "interface"]


# -- evaluator
@pytest.fixture(scope="module")
def bank(tmp_path_factory):
    root = tmp_path_factory.mktemp("bank")
    run_generation(load_settings(), CLEAN, BOX, REPO, root / "tasks", root / "results", root / "logs", ["A", "B"], 3, 42, echo=lambda *_: None)
    return root


class FakeClient(LLMClient):
    def __init__(self, reply):
        super().__init__("mock", "fake")
        self.reply = reply

    def complete_json(self, kind, system, user, context=None):
        return self.reply(context) if callable(self.reply) else self.reply


def run_one(bank, reply):
    task_dir = sorted((bank / "tasks").iterdir())[0]
    return solve_task(FakeClient(reply), task_dir, REPO, BOX, 42), task_dir


def test_correct_patch_passes_and_failures_are_classified(bank):
    ref = lambda ctx: {"patch": (Path(ctx["task_dir"]) / "solution.patch").read_text()}
    assert run_one(bank, ref)[0].passed
    assert run_one(bank, {"patch": ""})[0].failure_type == "empty_patch"
    assert run_one(bank, {"patch": "garbage"})[0].failure_type == "patch_apply_error"
    assert run_one(bank, {"patch": make_diff("tests/test_cart.py", "x\n", "y\n")})[0].failure_type == "forbidden_path"
    path = "shop/pricing.py"
    noop = make_diff(path, (REPO / path).read_text(), (REPO / path).read_text() + "\nUNUSED = 1\n")
    assert run_one(bank, {"patch": noop})[0].failure_type == "hidden_test_failure"
    assert run_one(bank, lambda ctx: (_ for _ in ()).throw(__import__("src.llm", fromlist=["x"]).LLMError("boom")))[0].failure_type == "model_error"


def test_full_file_replies_are_converted_to_a_patch(bank):
    rec, task_dir = run_one(bank, lambda ctx: {"files": {"shop/pricing.py": (REPO / "shop/pricing.py").read_text() + "\nZ = 1\n"}})
    assert rec.failure_type == "hidden_test_failure"      # applies cleanly, but does not solve the task


def test_model_never_sees_tests_or_solution(bank):
    seen = {}
    def spy(ctx):
        return {"patch": ""}
    class Spy(FakeClient):
        def complete_json(self, kind, system, user, context=None):
            seen["user"] = user
            return {"patch": ""}
    task_dir = sorted((bank / "tasks").iterdir())[0]
    solve_task(Spy(spy), task_dir, REPO, BOX, 42)
    assert "test_task" not in seen["user"] and "solution.patch" not in seen["user"] and "# Task" in seen["user"]


def test_relevant_files_picks_top_k_by_similarity():
    files = relevant_files(REPO, "orders place_order cancel_order restock inventory", 2)
    assert len(files) == 2 and "shop/orders.py" in files


def test_evaluate_writes_results_with_pass_at_1(bank):
    out = evaluate(["mock-weak", "mock-strong"], bank / "tasks", REPO, BOX, 42, bank / "results", echo=lambda *_: None)
    assert (bank / "results" / "eval.json").exists() and set(out["models"]) == {"mock-weak", "mock-strong"}
    strong = out["models"]["mock-strong"]
    assert strong["n"] == out["n_tasks"] and 0 <= strong["pass_at_1"] <= 1 and "by_difficulty" in strong and "by_track" in strong


def test_evaluation_is_deterministic(bank):
    a = evaluate(["mock-weak"], bank / "tasks", REPO, BOX, 42, bank / "r1", echo=lambda *_: None)
    b = evaluate(["mock-weak"], bank / "tasks", REPO, BOX, 42, bank / "r2", echo=lambda *_: None)
    assert a == b


def test_summarize_counts_failure_types():
    from src.schemas import EvalRecord
    rows = [EvalRecord(task_id=str(i), model="m", track="A", difficulty="easy", passed=i == 0, failure_type=None if i == 0 else "empty_patch") for i in range(4)]
    assert summarize(rows)["m"]["failure_types"] == {"empty_patch": 3} and summarize(rows)["m"]["pass_at_1"] == 0.25
