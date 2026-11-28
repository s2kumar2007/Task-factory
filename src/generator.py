"""Task generation. Track A: the LLM writes a feature/edge-case task. Track B (Phase 6): bug injection."""
from __future__ import annotations

import ast
import random
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Sequence

from src.llm import LLMClient, LLMError
from src.mutator import BUG_KINDS, Mutation, apply_mutation, find_mutations
from src.sandbox import count_changed_lines, make_diff, patch_paths
from src.schemas import BugReportBundle, Difficulty, LLMOutputError, ModuleInfo, RepoIndex, TaskBundle, validate_bundle

TEST_PRELUDE = '''import pytest


def require(obj, name):
    """Assertion-style check that `obj` already defines `name`; returns it."""
    assert hasattr(obj, name), f"{getattr(obj, '__name__', type(obj).__name__)}.{name} is not implemented"
    return getattr(obj, name)


def must_run(fn, *args, **kwargs):
    """Call fn; an unexpected exception becomes a test failure instead of a harness error."""
    try:
        return fn(*args, **kwargs)
    except Exception as exc:
        pytest.fail(f"{getattr(fn, '__name__', fn)} raised {type(exc).__name__}: {exc}")


def expect_error(exc_type, fn, *args, **kwargs):
    """Assert that fn raises exc_type; any other outcome is a test failure."""
    try:
        fn(*args, **kwargs)
    except exc_type as exc:
        return exc
    except Exception as exc:
        pytest.fail(f"expected {exc_type.__name__}, got {type(exc).__name__}: {exc}")
    pytest.fail(f"DID NOT RAISE {exc_type.__name__}")


'''

CATEGORIES_A: Dict[str, str] = {
    "new-helper": "add ONE new public function or method that does not exist yet",
    "edge-case": "an existing function mishandles an edge case; specify the exact corrected behaviour",
    "validation": "add input validation that raises specific exception types for bad input",
    "behavior-change": "extend an existing function in a backward-compatible way (for example a new optional parameter)",
    "cross-module-feature": "a small feature that needs coordinated edits in at least two modules",
}

SYSTEM_A = """You are a senior engineer who turns an existing Python repository into realistic coding tasks for evaluating AI models.
Reply with ONE JSON object and nothing else, with these keys:
  "prompt_md":      the task description a developer would receive (Markdown).
  "solution_files": (preferred) JSON object mapping each changed relative file path to its COMPLETE new file content, e.g. {"pkg/mod.py": "..."}.
                    Alternatively, you may provide "solution_patch": a unified git diff (`diff --git`, `---`, `+++`, `@@` hunks) instead of "solution_files".
  "test_code":      pytest test functions (no imports of the harness helpers) that verify the task.
Rules:
- prompt_md must name the exact functions/classes/parameters, their signatures, return values and error behaviour, with a few concrete examples.
- Tests must FAIL on the current repo with an assertion failure and PASS after the patch. Import only modules that exist today.
  The harness prepends three helpers: require(obj, "name") asserts that a not-yet-implemented attribute exists and returns it;
  must_run(fn, *args, **kwargs) calls fn and turns unexpected exceptions into test failures; expect_error(ExcType, fn, *args) asserts that fn raises ExcType. Use them instead of importing or calling new names directly.
- Every new function/class/parameter/constant name used by the tests must appear in prompt_md.
- The patch must not break the repo's existing tests, and must not touch tests/. Everything must be deterministic (no clocks, randomness or network).
"""


@dataclass
class Candidate:
    task_id: str
    track: str                       # "A" or "B"
    category: str
    slot: str
    target_files: List[str]
    prompt_md: str
    solution_patch: str
    test_code: str                   # final test_task.py content (prelude included)
    setup_patch: str = ""            # Track B: injects the bug into the base repo
    context: Dict[str, object] = field(default_factory=dict)


@dataclass
class GenerationOutcome:
    task_id: str
    track: str
    category: str
    slot: str
    candidate: Optional[Candidate]
    error: Optional[str] = None


@dataclass
class Plan:
    slot: str
    module_path: str
    category: str


def finalize_test_code(body: str) -> str:
    """Prepend the shared test helpers unless the model already defined them."""
    return body if "def require(" in body else TEST_PRELUDE + body.lstrip("\n")


def validate_repo_relative_path(repo: Path, rel_path: str) -> str:
    """Ensure `rel_path` stays inside `repo` and does not touch tests/."""
    norm = rel_path.replace("\\", "/").strip()
    if not norm or norm.startswith("/") or Path(norm).is_absolute() or ":" in norm.split("/")[0]:
        raise LLMOutputError(f"forbidden path outside repo: {rel_path}")
    parts = Path(norm).parts
    if ".." in parts:
        raise LLMOutputError(f"forbidden path traversal: {rel_path}")
    repo_root = Path(repo).resolve()
    target = (repo_root / norm).resolve()
    if not target.is_relative_to(repo_root) or target == repo_root:
        raise LLMOutputError(f"forbidden path outside repo: {rel_path}")
    if parts[0] in ("tests", "test") or Path(norm).name in ("test_task.py", "conftest.py", "pytest.ini"):
        raise LLMOutputError(f"forbidden path in tests/: {rel_path}")
    return norm


def files_to_patch(repo: Path, files: Dict[str, str]) -> str:
    """Build a unified diff from {rel_path: new_content} using make_diff."""
    repo = Path(repo).resolve()
    diffs: List[str] = []
    for raw_path, new_content in files.items():
        norm = validate_repo_relative_path(repo, raw_path)
        target = repo / norm
        old_content = target.read_text(encoding="utf-8") if target.exists() else None
        diff = make_diff(norm, old_content, new_content)
        if diff:
            diffs.append(diff)
    patch = "".join(diffs)
    if not patch.strip():
        raise LLMOutputError("solution_files produced an empty patch")
    return patch


def resolve_solution_patch(repo: Path, bundle: TaskBundle) -> str:
    """Return a unified diff from either bundle.solution_files (preferred) or bundle.solution_patch."""
    if bundle.solution_files is not None:
        return files_to_patch(repo, bundle.solution_files)
    assert bundle.solution_patch is not None
    paths = patch_paths(bundle.solution_patch)
    if not paths:
        raise LLMOutputError("solution_patch touches no files")
    for p in paths:
        validate_repo_relative_path(repo, p)
    return bundle.solution_patch


def make_task_id(track: str, slot: str, seed: int) -> str:
    return f"{track.lower()}-{slot.replace(':', '-').replace('_', '-')}-s{seed}"


def _infer_packages(paths: Sequence[str]) -> set:
    pkgs = set()
    for p in paths:
        parts = Path(p).parts
        if len(parts) >= 2 and parts[0] == "src":
            pkgs.add(parts[1])
        elif len(parts) >= 2:
            pkgs.add(parts[0])
        elif parts:
            pkgs.add(Path(parts[0]).stem)
    return pkgs


def estimate_difficulty(solution_patch: str, test_code: str, packages: Optional[Sequence[str]] = None) -> Difficulty:
    """Heuristic: size of the reference change, number of files, and number of repo modules the tests touch."""
    changed = count_changed_lines(solution_patch)
    touched = patch_paths(solution_patch)
    files = len(touched)
    pkg_set = set(packages) if packages else _infer_packages(touched)
    modules = set()
    try:
        for node in ast.walk(ast.parse(test_code)):
            if isinstance(node, ast.ImportFrom) and node.module:
                if node.module in pkg_set:
                    modules.update(a.name for a in node.names)
                else:
                    top = node.module.split(".")[0]
                    if top in pkg_set and "." in node.module:
                        modules.add(node.module.split(".")[1])
            elif isinstance(node, ast.Import):
                for a in node.names:
                    top = a.name.split(".")[0]
                    if top in pkg_set and "." in a.name:
                        modules.add(a.name.split(".")[1])
    except SyntaxError:
        pass
    score = changed + 6 * max(files - 1, 0) + 4 * max(len(modules) - 1, 0)
    return Difficulty.easy if score <= 6 else Difficulty.medium if score <= 16 else Difficulty.hard


# ------------------------------------------------------------------------------ Track A
def plan_track_a(index: RepoIndex, llm: LLMClient, n: int, seed: int) -> List[Plan]:
    """Pick n distinct (module, category) slots, seeded. Excluded modules are never planned."""
    supported = llm.supported_slots("A")
    plans = []
    for module in index.usable_modules():
        stem = Path(module.path).stem
        if stem == "__init__":
            continue
        for category in CATEGORIES_A:
            slot = f"{stem}:{category}"
            if supported is None or slot in supported:
                plans.append(Plan(slot, module.path, category))
    plans.sort(key=lambda p: p.slot)
    random.Random(f"A-{seed}").shuffle(plans)
    return plans[:n]


def resolve_imported_modules(index: RepoIndex, module_path: str) -> List[ModuleInfo]:
    """Return RepoIndex modules directly imported by `module_path` (excluding itself)."""
    target = next((m for m in index.modules if m.path == module_path), None)
    if target is None:
        return []
    by_dotted = {m.module: m for m in index.modules}
    resolved: List[ModuleInfo] = []
    seen = {module_path}
    for imp in target.imports:
        mod = by_dotted.get(imp)
        if mod is not None and mod.path not in seen:
            seen.add(mod.path)
            resolved.append(mod)
    return resolved


def related_test_names(repo: Path, index: RepoIndex, module_path: str, limit: int = 15) -> List[str]:
    """Return names of existing tests related to `module_path` (names only)."""
    stem = Path(module_path).stem
    test_root = repo / index.test_dir if index.test_dir and index.test_dir != "." else repo
    if not test_root.exists():
        return []
    candidates = [
        p for p in sorted(test_root.rglob("*.py"))
        if p.stem in (f"test_{stem}", f"{stem}_test")
    ]
    names: List[str] = []
    for path in candidates:
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except (OSError, SyntaxError):
            continue
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test_"):
                names.append(node.name)
            elif isinstance(node, ast.ClassDef):
                for item in node.body:
                    if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)) and item.name.startswith("test_"):
                        names.append(f"{node.name}.{item.name}")
            if len(names) >= limit:
                return names[:limit]
    return names[:limit]


def build_prompt_a(
    index: RepoIndex, plan: Plan, repo: Path, avoid: List[str], max_prompt_chars: int = 24000,
) -> str:
    source = (repo / plan.module_path).read_text(encoding="utf-8")
    imported = resolve_imported_modules(index, plan.module_path)
    test_names = related_test_names(repo, index, plan.module_path)

    target_block = f"Target file `{plan.module_path}` (exact current content):\n```python\n{source}```\n\n"
    tests_block = f"Related existing tests for `{plan.module_path}` (names only): {', '.join(test_names) or 'none'}\n\n"
    footer = (
        f"Task category: {plan.category}: {CATEGORIES_A[plan.category]}.\n"
        f"Primary file to change: {plan.module_path}.\n"
        f"Other tasks already planned (do not duplicate them): {', '.join(avoid) or 'none'}.\n"
        "Return the JSON object now."
    )

    overview_block = f"Repository overview (signatures):\n{index.summary()}\n\n"
    imported_blocks = "".join(
        f"Directly imported module `{m.path}`:\n```python\n{(repo / m.path).read_text(encoding='utf-8')}```\n\n"
        for m in imported
    )
    extra = overview_block + imported_blocks
    full = extra + target_block + tests_block + footer
    if len(full) <= max_prompt_chars:
        return full

    marker = "\n... [truncated]\n\n"
    budget = max(0, max_prompt_chars - len(target_block) - len(tests_block) - len(footer) - len(marker))
    trimmed_extra = (extra[:budget] + marker) if budget > 0 else marker
    return trimmed_extra + target_block + tests_block + footer


def generate_track_a(
    index: RepoIndex, llm: LLMClient, repo: Path, n: int, seed: int, max_prompt_chars: int = 24000,
) -> List[GenerationOutcome]:
    repo = Path(repo).resolve()
    plans = plan_track_a(index, llm, n, seed)
    outcomes: List[GenerationOutcome] = []
    for plan in plans:
        task_id = make_task_id("A", plan.slot, seed)
        context = {"track": "A", "slot": plan.slot, "repo": str(repo), "seed": seed, "task_id": task_id}
        try:
            prompt = build_prompt_a(index, plan, repo, [p.slot for p in plans if p is not plan], max_prompt_chars=max_prompt_chars)
            raw = llm.complete_json("generate_a", SYSTEM_A, prompt, context)
            bundle: TaskBundle = validate_bundle(raw, TaskBundle)
            solution_patch = resolve_solution_patch(repo, bundle)
        except (LLMOutputError, LLMError) as exc:
            outcomes.append(GenerationOutcome(task_id, "A", plan.category, plan.slot, None, str(exc)))
            continue
        candidate = Candidate(
            task_id=task_id, track="A", category=plan.category, slot=plan.slot,
            target_files=patch_paths(solution_patch), prompt_md=bundle.prompt_md,
            solution_patch=solution_patch, test_code=finalize_test_code(bundle.test_code), context=context,
        )
        outcomes.append(GenerationOutcome(task_id, "A", plan.category, plan.slot, candidate))
    return outcomes


# ------------------------------------------------------------------------------ Track B
SYSTEM_B = """You write realistic bug reports and regression tests for a Python repository into which a bug has been injected.
Reply with ONE JSON object and nothing else, with exactly these string keys:
  "prompt_md": a bug report written by a user or QA engineer (Markdown): what happens, what was expected, concrete examples.
               Describe SYMPTOMS only. Do not name the file, line or cause of the bug and do not suggest the fix.
  "test_code": pytest test functions that FAIL on the buggy code with an assertion failure and PASS on the original code.
Use only the repo's existing public API. The harness prepends helpers: require(obj, "name"), must_run(fn, *args, **kwargs)
(turns unexpected exceptions into test failures) and expect_error(ExcType, fn, *args) (asserts fn raises ExcType).
Call the code under test through must_run / expect_error so that a wrong result or a wrong exception is an assertion-style failure.
Tests must be deterministic and cover the boundary values around the bug.
"""


@dataclass
class BPlan:
    slot: str            # "<module>:<function>:<kind>"
    mutation: Mutation


def plan_track_b(index: RepoIndex, llm: LLMClient, repo: Path, n: int, seed: int) -> List[BPlan]:
    """One injected bug per (file, kind) group, chosen with a seeded RNG, in functions the provider can handle."""
    supported = llm.supported_slots("B")
    groups: Dict[tuple, List[Mutation]] = {}
    for module in index.usable_modules():
        stem = Path(module.path).stem
        for m in find_mutations((Path(repo) / module.path).read_text(), module.path, BUG_KINDS):
            if m.function != "<module>" and (supported is None or f"{stem}:{m.function}" in supported):
                groups.setdefault((module.path, m.kind), []).append(m)
    rng = random.Random(f"B-{seed}")
    keys = sorted(groups)
    rng.shuffle(keys)
    plans = []
    for key in keys[:n]:
        m = rng.choice(groups[key])
        plans.append(BPlan(f"{Path(m.path).stem}:{m.function}:{m.kind}", m))
    return plans


def build_prompt_b(plan: BPlan, original: str, buggy_diff: str) -> str:
    return (
        f"File `{plan.mutation.path}` (original, correct content):\n```python\n{original}```\n\n"
        f"The injected bug ({plan.mutation.kind}) as a diff:\n```diff\n{buggy_diff}```\n"
        "Write the bug report and the test now."
    )


def generate_track_b(index: RepoIndex, llm: LLMClient, repo: Path, n: int, seed: int) -> List[GenerationOutcome]:
    repo = Path(repo).resolve()
    outcomes: List[GenerationOutcome] = []
    for plan in plan_track_b(index, llm, repo, n, seed):
        m = plan.mutation
        task_id = make_task_id("B", plan.slot.replace(":", "-").replace(".", "-").lower(), seed)
        original = (repo / m.path).read_text()
        buggy = apply_mutation(original, m)
        setup_patch, solution_patch = make_diff(m.path, original, buggy), make_diff(m.path, buggy, original)
        context = {"track": "B", "slot": plan.slot, "function_key": f"{Path(m.path).stem}:{m.function}", "repo": str(repo),
                   "seed": seed, "task_id": task_id,
                   "mutation": {"kind": m.kind, "path": m.path, "function": m.function, "original": m.original, "replacement": m.replacement}}
        try:
            raw = llm.complete_json("generate_b", SYSTEM_B, build_prompt_b(plan, original, setup_patch), context)
            bundle = validate_bundle(raw, BugReportBundle)
        except (LLMOutputError, LLMError) as exc:
            outcomes.append(GenerationOutcome(task_id, "B", f"bugfix:{m.kind}", plan.slot, None, str(exc)))
            continue
        candidate = Candidate(
            task_id=task_id, track="B", category=f"bugfix:{m.kind}", slot=plan.slot, target_files=[m.path],
            prompt_md=bundle.prompt_md, solution_patch=solution_patch, test_code=finalize_test_code(bundle.test_code),
            setup_patch=setup_patch, context=context,
        )
        outcomes.append(GenerationOutcome(task_id, "B", candidate.category, plan.slot, candidate))
    return outcomes
