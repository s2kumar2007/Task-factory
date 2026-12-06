from dataclasses import replace
from pathlib import Path

import pytest

from src.analyzer import analyze_repo
from src.generator import finalize_test_code, generate_track_a
from src.llm import LLMClient
from src.sandbox import Sandbox, make_diff
from src.validators import Validator, is_assertion_failure, load_task_dir

REPO = Path(__file__).resolve().parents[1] / "repos" / "sample-shop-api"
BOX = Sandbox(mode="local", timeout_sec=15)
VALIDATOR = Validator(REPO, BOX)


@pytest.fixture(scope="module")
def good():
    index = analyze_repo(REPO, BOX)
    outcomes = generate_track_a(index, LLMClient("mock", "mock-clean"), REPO, 14, 42)
    return next(
        (o.candidate for o in outcomes if o.slot == "pricing:new-helper" and o.candidate is not None),
        next(o.candidate for o in outcomes if o.candidate is not None),
    )


def gates(task):
    result = VALIDATOR.run_gates(task)
    return {g.name: g.passed for g in result.gates}, result


def test_good_task_passes_all_three_gates(good):
    status, result = gates(good)
    assert status == {"gate1": True, "gate2": True, "gate3": True} and result.passed


def test_patch_that_does_not_apply_fails_gate2(good):
    lines = good.solution_patch.splitlines()
    first_context = next(i for i, line in enumerate(lines) if line.startswith(" ") and line.strip())
    lines[first_context] = " this context line does not exist in the file"
    status, result = gates(replace(good, solution_patch="\n".join(lines) + "\n"))
    assert status == {"gate1": True, "gate2": False}
    assert "git apply failed" in result.first_failure.detail


def test_test_that_always_passes_fails_gate1(good):
    status, result = gates(replace(good, test_code=finalize_test_code("def test_nothing():\n    assert True\n")))
    assert status == {"gate1": False} and "PASSES on the base repo" in result.first_failure.detail


def test_import_error_fails_gate1(good):
    code = finalize_test_code("from shop.pricing import does_not_exist\n\n\ndef test_x():\n    assert does_not_exist(1)\n")
    status, result = gates(replace(good, test_code=code))
    assert status == {"gate1": False} and "collection/import error" in result.first_failure.detail


def test_syntax_error_fails_gate1(good):
    status, result = gates(replace(good, test_code="def test_x(:\n    pass\n"))
    assert status == {"gate1": False} and "collection/import error" in result.first_failure.detail


def test_non_assertion_failure_fails_gate1(good):
    code = finalize_test_code("def test_x():\n    1 / 0\n")
    status, result = gates(replace(good, test_code=code))
    assert status == {"gate1": False} and "non-assertion error" in result.first_failure.detail


def test_infinite_loop_times_out_in_gate1(good):
    code = finalize_test_code("def test_x():\n    while True:\n        pass\n")
    status, result = gates(replace(good, test_code=code))
    assert status == {"gate1": False} and "timed out" in result.first_failure.detail


def test_wrong_solution_fails_gate2(good):
    path = "shop/pricing.py"
    old = (REPO / path).read_text()
    wrong = old + '\n\ndef format_cents(amount_cents: int) -> str:\n    return str(amount_cents)\n'
    status, result = gates(replace(good, solution_patch=make_diff(path, old, wrong)))
    assert status == {"gate1": True, "gate2": False} and "fails after applying" in result.first_failure.detail


def test_regression_breaking_solution_fails_gate3(good):
    path = "shop/pricing.py"
    old = (REPO / path).read_text()
    patched_ok = old + '\n\ndef format_cents(amount_cents: int) -> str:\n    sign = "-" if amount_cents < 0 else ""\n' \
        '    dollars, cents = divmod(abs(amount_cents), 100)\n    return f"{sign}${dollars}.{cents:02d}"\n'
    breaking = patched_ok.replace("TAX_RATE_PERCENT = 8", "TAX_RATE_PERCENT = 9")
    status, result = gates(replace(good, solution_patch=make_diff(path, old, breaking)))
    assert status == {"gate1": True, "gate2": True, "gate3": False}
    assert "existing tests fail" in result.first_failure.detail


def test_task_must_not_pass_gate1_if_only_some_failures_are_assertions(good):
    code = finalize_test_code("def test_a():\n    assert 1 == 2\n\n\ndef test_b():\n    {}['x']\n")
    status, _ = gates(replace(good, test_code=code))
    assert status == {"gate1": False}


@pytest.mark.parametrize("message,expected", [
    ("assert 1 == 2", True), ("AssertionError: x is not implemented\nassert False", True),
    ("Failed: DID NOT RAISE <class 'ValueError'>", True), ("ImportError: boom", False),
    ("AttributeError: no attr", False), ("", False),
])
def test_is_assertion_failure(message, expected):
    assert is_assertion_failure(message) is expected


def test_load_task_dir_roundtrip(good, tmp_path):
    (tmp_path / "prompt.md").write_text(good.prompt_md)
    (tmp_path / "solution.patch").write_text(good.solution_patch)
    (tmp_path / "test_task.py").write_text(good.test_code)
    loaded = load_task_dir(tmp_path)
    assert loaded.solution_patch == good.solution_patch and loaded.setup_patch == ""
    assert VALIDATOR.run_gates(loaded).passed


def test_track_a_accepts_missing_api_errors_but_track_b_does_not(good):
    """A new-feature test may hit API that does not exist yet (TypeError/AttributeError): a valid fail-to-pass for Track A."""
    code = finalize_test_code("def test_x():\n    int('1', unknown_new_flag=True)\n")
    assert gates(replace(good, test_code=code, track="A"))[1].get("gate1").passed
    status, result = gates(replace(good, test_code=code, track="B"))
    assert status == {"gate1": False} and "non-assertion error" in result.first_failure.detail
    strict = Validator(REPO, BOX, VALIDATOR.settings.model_copy(update={"accept_missing_api_track_a": False}))
    assert not strict.gate1(replace(good, test_code=code, track="A")).passed


def test_name_error_still_fails_gate1_for_track_a(good):
    code = finalize_test_code("def test_x():\n    undefined_helper()\n")
    status, result = gates(replace(good, test_code=code, track="A"))
    assert status == {"gate1": False}
