from pathlib import Path

import pytest

from src.analyzer import analyze_repo
from src.generator import (CATEGORIES_A, TEST_PRELUDE, Plan, build_prompt_a, estimate_difficulty, finalize_test_code,
                           generate_track_a, generate_track_b, make_task_id, plan_track_a, resolve_imported_modules)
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


def test_track_b_llm_bug_injector_valid_and_invalid(index, monkeypatch):
    from src import llm as llm_mod

    monkeypatch.setenv("GROQ_API_KEY", "k")
    monkeypatch.setattr(llm_mod, "_post_json", lambda *a, **k: {})
    client = LLMClient("groq", cache=False)

    # 1. Valid single-function injection
    def fake_valid(kind, system, user, context=None):
        if kind == "inject_bug":
            path = user.split("Full file `")[1].split("`")[0]
            orig = (REPO / path).read_text(encoding="utf-8")
            # Pick the target function name from user prompt and modify its body
            fn_name = user.split("Target function `")[1].split("`")[0]
            short_name = fn_name.split(".")[-1]
            lines = orig.splitlines()
            in_fn = False
            for i, line in enumerate(lines):
                if f"def {short_name}(" in line:
                    in_fn = True
                elif in_fn and line.lstrip().startswith("return "):
                    indent = line[: len(line) - len(line.lstrip())]
                    lines[i] = f"{indent}return None"
                    break
            return {"buggy_source": "\n".join(lines) + "\n", "bug_description": f"INTERNAL_SECRET_DESC in {fn_name}"}
        return {
            "prompt_md": "Users report incorrect return value from the helper when called with standard inputs.",
            "test_code": "def test_regression():\n    assert 1 == 2\n",
        }

    monkeypatch.setattr(client, "complete_json", fake_valid)
    outcomes = generate_track_b(index, client, REPO, 1, 42, mode="llm", box=BOX)
    assert len(outcomes) == 1 and outcomes[0].candidate is not None
    cand = outcomes[0].candidate
    assert cand.bug_origin == "llm"
    assert "INTERNAL_SECRET_DESC" not in cand.prompt_md
    assert cand.setup_patch and cand.solution_patch

    # 2. Injection touching two functions is rejected
    def fake_two_funcs(kind, system, user, context=None):
        if kind == "inject_bug":
            path = user.split("Full file `")[1].split("`")[0]
            orig = (REPO / path).read_text(encoding="utf-8")
            lines = orig.splitlines()
            changed_lines = 0
            for i, line in enumerate(lines):
                if line.lstrip().startswith("return ") and changed_lines < 2:
                    indent = line[: len(line) - len(line.lstrip())]
                    lines[i] = f"{indent}return None"
                    changed_lines += 1
            return {"buggy_source": "\n".join(lines) + "\n", "bug_description": "changed two functions"}
        return {"prompt_md": "x" * 70, "test_code": "def test_x():\n    assert False\n"}

    monkeypatch.setattr(client, "complete_json", fake_two_funcs)
    out_two = generate_track_b(index, client, REPO, 1, 42, mode="llm")
    assert out_two[0].candidate is None and "modify exactly" in out_two[0].error

    # 3. Syntactically invalid injection is rejected
    def fake_syntax(kind, system, user, context=None):
        if kind == "inject_bug":
            return {"buggy_source": "def broken(:\n    pass\n", "bug_description": "syntax error"}
        return {"prompt_md": "x" * 70, "test_code": "def test_x():\n    assert False\n"}

    monkeypatch.setattr(client, "complete_json", fake_syntax)
    out_syn = generate_track_b(index, client, REPO, 1, 42, mode="llm")
    assert out_syn[0].candidate is None and "syntax error" in out_syn[0].error

    # 4. Mock provider with mode='llm' falls back to ast with clear log line
    mock_out = generate_track_b(index, MOCK, REPO, 1, 42, mode="llm")
    assert len(mock_out) == 1 and mock_out[0].candidate is not None and mock_out[0].candidate.bug_origin == "ast"


def test_multifile_categories_and_difficulty(index):
    from src.sandbox import make_diff

    assert "refactor-with-behavior" in CATEGORIES_A
    assert "cross-module-feature" in CATEGORIES_A
    plan = Plan("pricing:refactor-with-behavior", "shop/pricing.py", "refactor-with-behavior", ["shop/orders.py", "shop/cart.py"])
    prompt = build_prompt_a(index, plan, REPO, [])
    assert "Files you may change" in prompt and "shop/orders.py" in prompt and "shop/cart.py" in prompt

    p1 = make_diff("pkg/a.py", "x = 1\n", "x = 2\n")
    p2 = make_diff("pkg/b.py", "y = 1\n", "y = 2\n")
    p3 = make_diff("pkg/c.py", "z = 1\n", "z = 2\n")
    assert estimate_difficulty(p1 + p2, "def test_x(): pass", packages=["pkg"]).value in {"medium", "hard"}
    assert estimate_difficulty(p1 + p2 + p3, "def test_x(): pass", packages=["pkg"]).value == "hard"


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


def test_track_b_llm_bug_injector_valid_and_invalid(index, monkeypatch):
    from src import llm as llm_mod

    monkeypatch.setenv("GROQ_API_KEY", "k")
    monkeypatch.setattr(llm_mod, "_post_json", lambda *a, **k: {})
    client = LLMClient("groq", cache=False)

    # 1. Valid single-function injection
    def fake_valid(kind, system, user, context=None):
        if kind == "inject_bug":
            path = user.split("Full file `")[1].split("`")[0]
            orig = (REPO / path).read_text(encoding="utf-8")
            # Pick the target function name from user prompt and modify its body
            fn_name = user.split("Target function `")[1].split("`")[0]
            short_name = fn_name.split(".")[-1]
            lines = orig.splitlines()
            in_fn = False
            for i, line in enumerate(lines):
                if f"def {short_name}(" in line:
                    in_fn = True
                elif in_fn and line.lstrip().startswith("return "):
                    indent = line[: len(line) - len(line.lstrip())]
                    lines[i] = f"{indent}return None"
                    break
            return {"buggy_source": "\n".join(lines) + "\n", "bug_description": f"INTERNAL_SECRET_DESC in {fn_name}"}
        return {
            "prompt_md": "Users report incorrect return value from the helper when called with standard inputs.",
            "test_code": "def test_regression():\n    assert 1 == 2\n",
        }

    monkeypatch.setattr(client, "complete_json", fake_valid)
    outcomes = generate_track_b(index, client, REPO, 1, 42, mode="llm", box=BOX)
    assert len(outcomes) == 1 and outcomes[0].candidate is not None
    cand = outcomes[0].candidate
    assert cand.bug_origin == "llm"
    assert "INTERNAL_SECRET_DESC" not in cand.prompt_md
    assert cand.setup_patch and cand.solution_patch

    # 2. Injection touching two functions is rejected
    def fake_two_funcs(kind, system, user, context=None):
        if kind == "inject_bug":
            path = user.split("Full file `")[1].split("`")[0]
            orig = (REPO / path).read_text(encoding="utf-8")
            lines = orig.splitlines()
            changed_lines = 0
            for i, line in enumerate(lines):
                if line.lstrip().startswith("return ") and changed_lines < 2:
                    indent = line[: len(line) - len(line.lstrip())]
                    lines[i] = f"{indent}return None"
                    changed_lines += 1
            return {"buggy_source": "\n".join(lines) + "\n", "bug_description": "changed two functions"}
        return {"prompt_md": "x" * 70, "test_code": "def test_x():\n    assert False\n"}

    monkeypatch.setattr(client, "complete_json", fake_two_funcs)
    out_two = generate_track_b(index, client, REPO, 1, 42, mode="llm")
    assert out_two[0].candidate is None and "modify exactly" in out_two[0].error

    # 3. Syntactically invalid injection is rejected
    def fake_syntax(kind, system, user, context=None):
        if kind == "inject_bug":
            return {"buggy_source": "def broken(:\n    pass\n", "bug_description": "syntax error"}
        return {"prompt_md": "x" * 70, "test_code": "def test_x():\n    assert False\n"}

    monkeypatch.setattr(client, "complete_json", fake_syntax)
    out_syn = generate_track_b(index, client, REPO, 1, 42, mode="llm")
    assert out_syn[0].candidate is None and "syntax error" in out_syn[0].error

    # 4. Mock provider with mode='llm' falls back to ast with clear log line
    mock_out = generate_track_b(index, MOCK, REPO, 1, 42, mode="llm")
    assert len(mock_out) == 1 and mock_out[0].candidate is not None and mock_out[0].candidate.bug_origin == "ast"


def test_multifile_categories_and_difficulty(index):
    from src.sandbox import make_diff

    assert "refactor-with-behavior" in CATEGORIES_A
    assert "cross-module-feature" in CATEGORIES_A
    plan = Plan("pricing:refactor-with-behavior", "shop/pricing.py", "refactor-with-behavior", ["shop/orders.py", "shop/cart.py"])
    prompt = build_prompt_a(index, plan, REPO, [])
    assert "Files you may change" in prompt and "shop/orders.py" in prompt and "shop/cart.py" in prompt

    p1 = make_diff("pkg/a.py", "x = 1\n", "x = 2\n")
    p2 = make_diff("pkg/b.py", "y = 1\n", "y = 2\n")
    p3 = make_diff("pkg/c.py", "z = 1\n", "z = 2\n")
    assert estimate_difficulty(p1 + p2, "def test_x(): pass", packages=["pkg"]).value in {"medium", "hard"}
    assert estimate_difficulty(p1 + p2 + p3, "def test_x(): pass", packages=["pkg"]).value == "hard"


def test_validate_llm_bundle_strips_meta_keys_and_empty_alt_fields():
    from src.generator import validate_llm_bundle
    from src.schemas import LLMOutputError, TaskBundle

    raw = {
        "task_id": "a-x-s1",
        "task_category": "new-helper",
        "target_file": "pkg/mod.py",
        "tags": ["helper"],
        "prompt_md": "Implement `f()` returning 1 with full docstring and error checks in pkg/mod.py.",
        "solution_files": {"pkg/mod.py": "def f():\n    return 1\n"},
        "solution_patch": "",
        "test_code": "def test_f():\n    assert 1 == 1\n",
    }
    bundle = validate_llm_bundle(raw, TaskBundle)
    assert bundle.solution_files == {"pkg/mod.py": "def f():\n    return 1\n"} and bundle.solution_patch is None

    patch_only = {
        "task_category": "edge-case",
        "prompt_md": "Fix `f()` in pkg/mod.py so negative inputs raise ValueError reliably.",
        "solution_files": {},
        "solution_patch": "diff --git a/pkg/mod.py b/pkg/mod.py\n--- a/pkg/mod.py\n+++ b/pkg/mod.py\n@@ -1 +1 @@\n-x=1\n+x=2\n",
        "test_code": "def test_f():\n    assert 1 == 1\n",
    }
    bundle2 = validate_llm_bundle(patch_only, TaskBundle)
    assert bundle2.solution_files is None and bundle2.solution_patch is not None

    with pytest.raises(LLMOutputError):
        validate_llm_bundle({"prompt_md": "short", "test_code": "def test_f(): pass"}, TaskBundle)


def test_splice_buggy_function_preserves_indentation():
    from src.generator import _splice_buggy_function

    original = "class Box:\n    def get(self, x: int) -> int:\n        return x + 1\n\n    def other(self):\n        return 0\n"
    spliced = _splice_buggy_function(original, "def get(self, x: int) -> int:\n    return x - 1", 2, 3)
    assert "    def get(self, x: int) -> int:\n        return x - 1" in spliced
    assert "    def other(self):" in spliced


def test_truncated_large_solution_files_falls_back_to_patch(tmp_path):
    from src.generator import resolve_solution_patch
    from src.schemas import LLMOutputError, TaskBundle

    big = "\n".join(f"x_{i} = {i}" for i in range(350)) + "\n"
    (tmp_path / "big.py").write_text(big, encoding="utf-8")
    valid_patch = "diff --git a/big.py b/big.py\n--- a/big.py\n+++ b/big.py\n@@ -1 +1 @@\n-x_0 = 0\n+x_0 = 99\n"

    bad_only = TaskBundle(
        prompt_md="Update big.py `x_0` to equal 99 instead of 0 and preserve all remaining definitions.",
        solution_files={"big.py": "1: x_0 = 99\n... [349 more lines truncated]\n"},
        test_code="def test_big():\n    assert True\n",
    )
    with pytest.raises(LLMOutputError, match="truncated"):
        resolve_solution_patch(tmp_path, bad_only)

    with_fallback = TaskBundle(
        prompt_md="Update big.py `x_0` to equal 99 instead of 0 and preserve all remaining definitions.",
        solution_files={"big.py": "x_0 = 99\n"},
        solution_patch=valid_patch,
        test_code="def test_big():\n    assert True\n",
    )
    resolved = resolve_solution_patch(tmp_path, with_fallback)   # re-applied and regenerated with standard context
    assert "-x_0 = 0\n+x_0 = 99\n" in resolved and resolved.startswith("diff --git a/big.py b/big.py")


def test_missing_repo_module_imports_are_added(tmp_path):
    from src.generator import add_missing_imports, finalize_test_code

    pkg = tmp_path / "src" / "demo"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text("")
    (pkg / "utils.py").write_text("def f():\n    return 1\n")
    body = "def test_a():\n    assert utils.f() == 1\n    assert demo.utils is utils\n"
    fixed = add_missing_imports(body, tmp_path)
    assert fixed.startswith("from demo import utils\nimport demo\n") or fixed.startswith("import demo\nfrom demo import utils\n")
    already = "from demo import utils\n\ndef test_a(tmp_path):\n    x = 1\n    assert utils.f() == x\n"
    assert add_missing_imports(already, tmp_path) == already
    assert add_missing_imports(body, None) == body
    assert "def require(" in finalize_test_code(body, tmp_path)


def test_plan_track_a_skips_used_slots():
    from src.analyzer import analyze_repo
    from src.generator import plan_track_a
    from src.llm import LLMClient
    from src.sandbox import Sandbox

    repo = Path(__file__).resolve().parents[1] / "repos" / "sample-shop-api"
    index = analyze_repo(repo, Sandbox(mode="local", timeout_sec=15), run_tests=False)
    llm = LLMClient("mock", "mock-clean")
    first = plan_track_a(index, llm, 3, 42)
    rest = plan_track_a(index, llm, 3, 42, exclude_slots=[p.slot for p in first])
    assert first and not {p.slot for p in first} & {p.slot for p in rest}


def _mini_repo(tmp_path):
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "m.py").write_text("def a():\n    return 1\n\n\ndef b():\n    return 2\n", encoding="utf-8", newline="\n")
    return tmp_path


def test_solution_edits_become_a_clean_patch(tmp_path):
    from src.generator import edits_to_patch
    from src.sandbox import Sandbox

    repo = _mini_repo(tmp_path)
    patch = edits_to_patch(repo, [
        {"path": "pkg/m.py", "search": "    return 2\n", "replace": "    return 3\n"},
        {"path": "pkg/new.py", "search": "", "replace": "X = 1\n"},
    ])
    assert Sandbox(mode="local").apply_patch(repo, patch).ok
    assert (repo / "pkg" / "m.py").read_text(encoding="utf-8").endswith("return 3\n") and (repo / "pkg" / "new.py").exists()


def test_solution_edits_reject_ambiguous_or_missing_search(tmp_path):
    from src.generator import edits_to_patch
    from src.schemas import LLMOutputError

    repo = _mini_repo(tmp_path)
    with pytest.raises(LLMOutputError, match="exactly once"):
        edits_to_patch(repo, [{"path": "pkg/m.py", "search": "    return", "replace": "    yield"}])
    with pytest.raises(LLMOutputError, match="exactly once"):
        edits_to_patch(repo, [{"path": "pkg/m.py", "search": "not in file", "replace": "x"}])


def test_llm_diff_with_wrong_counts_and_bare_blank_lines_is_normalized(tmp_path):
    from src.generator import normalize_patch
    from src.sandbox import Sandbox

    repo = _mini_repo(tmp_path)
    bad = "```diff\n--- a/pkg/m.py\n+++ b/pkg/m.py\n@@ -1,9 +1,9 @@\n def a():\n-    return 1\n+    return 10\n\n```\n"
    fixed = normalize_patch(repo, bad)
    assert fixed != bad and Sandbox(mode="local").apply_patch(repo, fixed).ok
    assert "return 10" in (repo / "pkg" / "m.py").read_text(encoding="utf-8")
    hopeless = "--- a/pkg/m.py\n+++ b/pkg/m.py\n@@ -1,2 +1,2 @@\n-nothing like this\n+x\n"
    assert normalize_patch(repo, hopeless) == hopeless
