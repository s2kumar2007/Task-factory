import pytest

from src.schemas import (BugReportBundle, LLMOutputError, TaskBundle, load_settings, parse_llm_json, validate_bundle)

PATCH = "diff --git a/a.py b/a.py\n--- a/a.py\n+++ b/a.py\n@@ -1 +1,2 @@\n x = 1\n+y = 2\n"
PROMPT = "Implement `double(x)` in shop/pricing.py returning twice its integer argument and raising TypeError otherwise."
TEST = "def test_double():\n    assert 1 + 1 == 2\n"


def good():
    return {"prompt_md": PROMPT, "solution_patch": PATCH, "test_code": TEST}


def test_valid_bundle():
    assert validate_bundle(good()).prompt_md == PROMPT


@pytest.mark.parametrize("change", [
    {"solution_patch": "not a diff"}, {"test_code": "x = 1"}, {"prompt_md": "short"}, {"extra": "field"},
])
def test_invalid_bundles_rejected(change):
    with pytest.raises(LLMOutputError):
        validate_bundle({**good(), **change})


def test_missing_field_and_wrong_type():
    with pytest.raises(LLMOutputError):
        validate_bundle({"prompt_md": PROMPT})
    with pytest.raises(LLMOutputError):
        validate_bundle({**good(), "test_code": 5})


def test_bug_report_bundle():
    assert validate_bundle({"prompt_md": PROMPT, "test_code": TEST}, BugReportBundle).test_code == TEST


def test_solution_files_bundle_accepted_and_neither_rejected():
    bundle = validate_bundle({"prompt_md": PROMPT, "solution_files": {"a.py": "x = 2\n"}, "test_code": TEST})
    assert bundle.solution_files == {"a.py": "x = 2\n"} and bundle.solution_patch is None
    with pytest.raises(LLMOutputError):
        validate_bundle({"prompt_md": PROMPT, "test_code": TEST})
    with pytest.raises(LLMOutputError):
        validate_bundle({"prompt_md": PROMPT, "solution_files": {}, "test_code": TEST})


def test_parse_llm_json_handles_fences_and_prose():
    assert parse_llm_json('```json\n{"a": 1}\n```') == {"a": 1}
    assert parse_llm_json('Sure! Here it is: {"a": 1} hope that helps') == {"a": 1}
    for bad in ("no json", "{broken", "[1, 2]"):
        with pytest.raises(LLMOutputError):
            parse_llm_json(bad)


def test_settings_defaults_and_env_override(monkeypatch):
    monkeypatch.delenv("LLM_PROVIDER", raising=False)
    assert load_settings().llm.provider == "mock"
    monkeypatch.setenv("LLM_PROVIDER", "Groq")
    monkeypatch.setenv("LLM_MODEL", "m1")
    s = load_settings()
    assert (s.llm.provider, s.llm.model, s.sandbox.timeout_sec) == ("groq", "m1", 15)
