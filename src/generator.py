"""Task generation. Track A: the LLM writes a feature/edge-case task. Track B (Phase 6): bug injection."""
from __future__ import annotations

import ast
import random
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional

from src.llm import LLMClient, LLMError
from src.sandbox import count_changed_lines, patch_paths
from src.schemas import Difficulty, LLMOutputError, RepoIndex, TaskBundle, validate_bundle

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


'''

CATEGORIES_A: Dict[str, str] = {
    "new-helper": "add ONE new public function or method that does not exist yet",
    "edge-case": "an existing function mishandles an edge case; specify the exact corrected behaviour",
    "validation": "add input validation that raises specific exception types for bad input",
    "behavior-change": "extend an existing function in a backward-compatible way (for example a new optional parameter)",
    "cross-module-feature": "a small feature that needs coordinated edits in at least two modules",
}

SYSTEM_A = f"""You are a senior engineer who turns an existing Python repository into realistic coding tasks for evaluating AI models.
Reply with ONE JSON object and nothing else, with exactly these string keys:
  "prompt_md":      the task description a developer would receive (Markdown).
  "solution_patch": the reference solution as a unified git diff (`diff --git`, `---`, `+++`, `@@` hunks) that applies with `git apply` to the files shown.
  "test_code":      pytest test functions (no imports of the harness helpers) that verify the task.
Rules:
- prompt_md must name the exact functions/classes/parameters, their signatures, return values and error behaviour, with a few concrete examples.
- Tests must FAIL on the current repo with an assertion failure and PASS after the patch. Import only modules that exist today.
  The harness prepends two helpers: require(obj, "name") asserts that a not-yet-implemented attribute exists and returns it;
  must_run(fn, *args, **kwargs) calls fn and turns unexpected exceptions into test failures. Use them instead of importing or calling new names directly.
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


def make_task_id(track: str, slot: str, seed: int) -> str:
    return f"{track.lower()}-{slot.replace(':', '-').replace('_', '-')}-s{seed}"


def estimate_difficulty(solution_patch: str, test_code: str) -> Difficulty:
    """Heuristic: size of the reference change, number of files, and number of shop modules the tests touch."""
    changed = count_changed_lines(solution_patch)
    files = len(patch_paths(solution_patch))
    modules = set()
    try:
        for node in ast.walk(ast.parse(test_code)):
            if isinstance(node, ast.ImportFrom) and node.module:
                if node.module == "shop":
                    modules.update(a.name for a in node.names)
                elif node.module.startswith("shop."):
                    modules.add(node.module.split(".")[1])
            elif isinstance(node, ast.Import):
                modules.update(a.name.split(".")[1] for a in node.names if a.name.startswith("shop."))
    except SyntaxError:
        pass
    score = changed + 6 * max(files - 1, 0) + 4 * max(len(modules) - 1, 0)
    return Difficulty.easy if score <= 14 else Difficulty.medium if score <= 30 else Difficulty.hard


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


def build_prompt_a(index: RepoIndex, plan: Plan, repo: Path, avoid: List[str]) -> str:
    source = (repo / plan.module_path).read_text()
    return (
        f"Repository overview (signatures):\n{index.summary()}\n\n"
        f"Target file `{plan.module_path}` (exact current content):\n```python\n{source}```\n\n"
        f"Task category: {plan.category}: {CATEGORIES_A[plan.category]}.\n"
        f"Primary file to change: {plan.module_path}.\n"
        f"Other tasks already planned (do not duplicate them): {', '.join(avoid) or 'none'}.\n"
        "Return the JSON object now."
    )


def generate_track_a(index: RepoIndex, llm: LLMClient, repo: Path, n: int, seed: int) -> List[GenerationOutcome]:
    repo = Path(repo).resolve()
    plans = plan_track_a(index, llm, n, seed)
    outcomes: List[GenerationOutcome] = []
    for plan in plans:
        task_id = make_task_id("A", plan.slot, seed)
        context = {"track": "A", "slot": plan.slot, "repo": str(repo), "seed": seed, "task_id": task_id}
        try:
            raw = llm.complete_json("generate_a", SYSTEM_A, build_prompt_a(index, plan, repo, [p.slot for p in plans if p is not plan]), context)
            bundle: TaskBundle = validate_bundle(raw, TaskBundle)
        except (LLMOutputError, LLMError) as exc:
            outcomes.append(GenerationOutcome(task_id, "A", plan.category, plan.slot, None, str(exc)))
            continue
        candidate = Candidate(
            task_id=task_id, track="A", category=plan.category, slot=plan.slot,
            target_files=patch_paths(bundle.solution_patch), prompt_md=bundle.prompt_md,
            solution_patch=bundle.solution_patch, test_code=finalize_test_code(bundle.test_code), context=context,
        )
        outcomes.append(GenerationOutcome(task_id, "A", plan.category, plan.slot, candidate))
    return outcomes
