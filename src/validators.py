"""Validation gates for generated tasks.

Gate 1: test_task.py must FAIL on the base repo, with an assertion failure (not import/syntax/collection errors).
Gate 2: after solution.patch, test_task.py must PASS.
Gate 3: after solution.patch, the repo's existing tests must PASS.
(Flakiness, mutation score and interface checks are added further down.)
"""
from __future__ import annotations

import ast
from concurrent.futures import ThreadPoolExecutor
import hashlib
import random
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional

from src.analyzer import detect_test_dir
from src.generator import Candidate
from src.mutator import ALL_KINDS, apply_mutation, find_mutations, function_ranges
from src.sandbox import PytestResult, Sandbox, run_pytest
from src.schemas import PackageLayoutSettings, ValidationSettings

ASSERTION_PREFIXES = ("assert", "AssertionError", "Failed:")   # plain assert, assert with message, pytest.fail / DID NOT RAISE
# Track A (new features): the test may touch API that does not exist yet. These errors mean "feature missing",
# which is a legitimate fail-to-pass signal (NameError/SyntaxError stay rejected: those are bugs in the test).
MISSING_API_PREFIXES = ("TypeError", "AttributeError", "ImportError", "NotImplementedError")


@dataclass
class GateResult:
    name: str            # gate1 | gate2 | gate3 | flaky | mutation | interface
    passed: bool
    detail: str          # what a human (or the repair LLM) needs to see when it fails
    duration_sec: float = 0.0
    score: Optional[float] = None    # mutation score for the 'mutation' check


@dataclass
class ValidationResult:
    gates: List[GateResult] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        return bool(self.gates) and all(g.passed for g in self.gates)

    @property
    def first_failure(self) -> Optional[GateResult]:
        return next((g for g in self.gates if not g.passed), None)

    def get(self, name: str) -> Optional[GateResult]:
        return next((g for g in self.gates if g.name == name), None)


def is_assertion_failure(message: str) -> bool:
    return message.strip().startswith(ASSERTION_PREFIXES)


def is_missing_api_failure(message: str) -> bool:
    return message.strip().startswith(MISSING_API_PREFIXES)


def load_task_dir(
    path: Path, task_id: Optional[str] = None, layout: Optional[PackageLayoutSettings] = None,
) -> Candidate:
    """Read instruction/prompt, solution patch, test file (and bug.patch for Track B) from a task folder."""
    path = Path(path)
    lay = layout or PackageLayoutSettings()

    def pick(*names: str) -> Optional[Path]:
        for n in names:
            if (path / n).exists():
                return path / n
        return None

    setup = pick(lay.setup_patch_file, "bug.patch")
    prompt_path = pick(lay.instruction_file, lay.prompt_alias_file, "prompt.md", "instruction.md")
    patch_path = pick(lay.solution_patch_file, "solution.patch")
    test_path = pick(lay.test_file, "test_task.py")
    if not (prompt_path and patch_path and test_path):
        raise FileNotFoundError(f"incomplete task folder: {path}")
    return Candidate(
        task_id=task_id or path.name, track="B" if setup else "A", category="", slot="", target_files=[],
        prompt_md=prompt_path.read_text(encoding="utf-8"), solution_patch=patch_path.read_text(encoding="utf-8"),
        test_code=test_path.read_text(encoding="utf-8"), setup_patch=setup.read_text(encoding="utf-8") if setup else "",
    )


class Validator:
    def __init__(self, repo: Path, box: Sandbox, settings: Optional[ValidationSettings] = None) -> None:
        self.repo = Path(repo)
        self.box = box
        self.settings = settings or ValidationSettings()

    # -- helpers ----------------------------------------------------------------------
    def _run_test_task(self, task: Candidate, apply_solution: bool) -> "tuple[Optional[PytestResult], str]":
        """Fresh workspace (+ starting-state patch, + solution if asked), then run test_task.py.
        Returns (result, error); `error` is set when the solution patch fails to apply."""
        with self.box.workspace(self.repo, task.setup_patch or None) as work:
            if apply_solution:
                applied = self.box.apply_patch(work, task.solution_patch)
                if not applied.ok:
                    return None, f"git apply failed: {applied.stderr.strip() or 'unknown error'}"
            (work / "test_task.py").write_text(task.test_code, encoding="utf-8", newline="\n")
            return run_pytest(self.box, work, ["test_task.py"]), ""

    # -- gates ------------------------------------------------------------------------
    def gate1(self, task: Candidate) -> GateResult:
        start = time.monotonic()
        res, _ = self._run_test_task(task, apply_solution=False)
        assert res is not None
        if res.timed_out:
            detail, ok = "test_task.py timed out on the base repo", False
        elif res.errors or res.returncode in (2, 3, 4):
            detail, ok = f"collection/import error (not an assertion failure):\n{res.tail()}", False
        elif res.returncode == 0:
            detail, ok = "test_task.py PASSES on the base repo; it must fail", False
        elif res.returncode == 5 or res.failed == 0:
            detail, ok = "pytest collected no failing tests", False
        else:
            lenient = task.track == "A" and self.settings.accept_missing_api_track_a
            bad = [i for i in res.issues if i.kind == "failure" and not is_assertion_failure(i.message)
                   and not (lenient and is_missing_api_failure(i.message))]
            if bad:
                detail, ok = f"{bad[0].test_id} fails with a non-assertion error: {bad[0].message.splitlines()[0] if bad[0].message else '?'}\n{res.tail()}", False
            else:
                detail, ok = f"{res.failed} test(s) fail with assertion failures on the base repo", True
        return GateResult("gate1", ok, detail, time.monotonic() - start)

    def gate2(self, task: Candidate) -> GateResult:
        start = time.monotonic()
        res, error = self._run_test_task(task, apply_solution=True)
        if res is None:
            return GateResult("gate2", False, error, time.monotonic() - start)
        ok = res.all_passed
        detail = f"{res.passed} test(s) pass after the patch" if ok else f"test_task.py fails after applying solution.patch:\n{res.tail()}"
        return GateResult("gate2", ok, detail, time.monotonic() - start)

    def gate3(self, task: Candidate) -> GateResult:
        start = time.monotonic()
        test_dir = detect_test_dir(self.repo)
        targets = [test_dir] if test_dir and test_dir != "." else ()
        with self.box.workspace(self.repo, task.setup_patch or None) as work:
            applied = self.box.apply_patch(work, task.solution_patch)
            if not applied.ok:
                return GateResult("gate3", False, f"git apply failed: {applied.stderr.strip()}", time.monotonic() - start)
            res = run_pytest(self.box, work, targets, timeout_sec=self.box.regression_timeout_sec)
        ok = res.all_passed
        detail = f"{res.passed} existing test(s) still pass" if ok else self._regression_detail(res)
        return GateResult("gate3", ok, detail, time.monotonic() - start)

    @staticmethod
    def _regression_detail(res: PytestResult, limit: int = 8) -> str:
        """Name the existing tests the patch broke (and why), not pytest's progress dots."""
        if res.timed_out:
            return f"existing test suite timed out after the patch:\n{res.tail(800)}"
        broken = [i for i in res.issues if i.kind in ("failure", "error")]
        if not broken:
            return f"existing tests fail after the patch:\n{res.tail()}"
        lines = [f"existing tests fail after the patch ({res.failed} failed, {res.errors} error(s)); the patch must keep them passing:"]
        for issue in broken[:limit]:
            msg = (issue.message or "").strip().splitlines()
            lines.append(f"- {issue.test_id}: {msg[0][:300] if msg else issue.kind}")
        if len(broken) > limit:
            lines.append(f"- ... and {len(broken) - limit} more")
        first = broken[0]
        if first.message and len(first.message.splitlines()) > 1:
            lines.append(f"\nFirst failure in full:\n{first.message[-1500:]}")
        return "\n".join(lines)

    def run_gates(self, task: Candidate) -> ValidationResult:
        """Run gates 1-3 in order and stop at the first failure."""
        result = ValidationResult()
        for gate in (self.gate1, self.gate2, self.gate3):
            result.gates.append(gate(task))
            if not result.gates[-1].passed:
                break
        return result

    # -- extra checks -------------------------------------------------------------------
    def flakiness(self, task: Candidate) -> GateResult:
        """Run test_task.py after the patch several times (fresh workspace each); results must be identical and green."""
        start = time.monotonic()
        runs = max(self.settings.flaky_runs, 2)
        with ThreadPoolExecutor(max_workers=runs) as pool:
            outcomes = list(pool.map(lambda _: self._run_test_task(task, apply_solution=True), range(runs)))
        signatures, last = [], None
        for res, error in outcomes:
            if res is None:
                return GateResult("flaky", False, error, time.monotonic() - start)
            signatures.append(res.signature())
            last = res
        identical = all(sig == signatures[0] for sig in signatures)
        ok = identical and last.all_passed
        detail = f"{runs} runs gave identical passing results" if ok else (
            "results differ between runs (flaky test)" if not identical else f"tests fail after the patch:\n{last.tail()}")
        return GateResult("flaky", ok, detail, time.monotonic() - start)

    def mutation_score(self, task: Candidate) -> GateResult:
        """Mutate the code the solution touches (about 10 small AST mutations); every mutant should make the tests fail."""
        start = time.monotonic()
        mutants = []   # (path, patched source, Mutation)
        with self.box.workspace(self.repo, task.setup_patch or None) as work:
            applied = self.box.apply_patch(work, task.solution_patch)
            if not applied.ok:
                return GateResult("mutation", False, f"git apply failed: {applied.stderr.strip()}", time.monotonic() - start, 0.0)
            for path, lines in added_lines(task.solution_patch).items():
                source = (work / path).read_text(encoding="utf-8")
                ranges = function_ranges(ast.parse(source))
                for m in find_mutations(source, path, ALL_KINDS):
                    in_changed_function = m.function != "<module>" and any(
                        r[2] == m.function and any(r[0] <= n <= r[1] for n in lines) for r in ranges)
                    if m.lineno in lines or in_changed_function:
                        mutants.append((path, source, m))
        seed = int(hashlib.sha1(task.task_id.encode()).hexdigest()[:8], 16)
        random.Random(seed).shuffle(mutants)
        mutants = mutants[: self.settings.mutation_count]
        if not mutants:
            return GateResult("mutation", True, "no mutable code in the solution; nothing to score", time.monotonic() - start, None)
        def _run_mutant(item):
            path, source, m = item
            with self.box.workspace(self.repo, task.setup_patch or None) as work:
                self.box.apply_patch(work, task.solution_patch)
                (work / path).write_text(apply_mutation(source, m), encoding="utf-8", newline="\n")
                (work / "test_task.py").write_text(task.test_code, encoding="utf-8", newline="\n")
                res = run_pytest(self.box, work, ["test_task.py"])
            return m if res.all_passed else None

        with ThreadPoolExecutor(max_workers=min(4, len(mutants))) as pool:
            survivors = [m for m in pool.map(_run_mutant, mutants) if m is not None]
        score = (len(mutants) - len(survivors)) / len(mutants)
        ok = score >= self.settings.min_mutation_score
        detail = f"mutation score {score:.2f} ({len(mutants) - len(survivors)}/{len(mutants)} mutants killed)"
        if not ok:
            detail += "; the tests are too weak, these mutants survived:\n" + "\n".join(m.describe() for m in survivors)
        return GateResult("mutation", ok, detail, time.monotonic() - start, round(score, 3))

    def interface_check(self, task: Candidate) -> GateResult:
        """Every NEW name (function, class, method, parameter, constant, field) the tests use must appear in prompt.md."""
        start = time.monotonic()
        try:
            used = used_names(task.test_code)
        except SyntaxError:
            return GateResult("interface", False, "test_task.py has a syntax error", time.monotonic() - start)
        new: set = set()
        with self.box.workspace(self.repo, task.setup_patch or None) as work:
            before = {p: symbols((work / p).read_text(encoding="utf-8")) if (work / p).exists() else set() for p in patch_files(task.solution_patch)}
            applied = self.box.apply_patch(work, task.solution_patch)
            if not applied.ok:
                return GateResult("interface", False, f"git apply failed: {applied.stderr.strip()}", time.monotonic() - start)
            for path, old in before.items():
                new |= symbols((work / path).read_text(encoding="utf-8")) - old
        missing = sorted(n for n in new & used if not re.search(rf"\b{re.escape(n)}\b", task.prompt_md))
        ok = not missing
        detail = "all new names used by the tests are specified in prompt.md" if ok else (
            f"the tests use names the prompt never mentions: {', '.join(missing)}. Name them (with signatures) in prompt_md.")
        return GateResult("interface", ok, detail, time.monotonic() - start)

    def validate_all(self, task: Candidate) -> ValidationResult:
        """Gates 1-3, then (only if they pass) the flakiness check, mutation score and interface check."""
        result = self.run_gates(task)
        if result.passed:
            for check in (self.flakiness, self.mutation_score, self.interface_check):
                result.gates.append(check(task))
                if not result.gates[-1].passed:
                    break
        return result


# ----------------------------------------------------------------------------- helpers for the extra checks
def patch_files(patch: str) -> List[str]:
    from src.sandbox import patch_paths
    return patch_paths(patch)


def added_lines(patch: str) -> "dict[str, set]":
    """New-file line numbers of the lines a unified diff adds, per path."""
    result: dict = {}
    path, new_line = None, 0
    for line in patch.splitlines():
        if line.startswith("+++ b/"):
            path = line[6:]
            result.setdefault(path, set())
        elif line.startswith("@@"):
            match = re.match(r"@@ -\d+(?:,\d+)? \+(\d+)", line)
            new_line = int(match.group(1)) if match else 0
        elif path and line.startswith("+") and not line.startswith("+++"):
            result[path].add(new_line)
            new_line += 1
        elif path and line.startswith(" "):
            new_line += 1
    return result


def symbols(source: str) -> set:
    """Names a module defines: functions, classes, parameters, module/class-level assignments and annotated fields."""
    names: set = set()
    tree = ast.parse(source)
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            names.add(node.name)
            names.update(a.arg for a in [*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs])
        elif isinstance(node, ast.ClassDef):
            names.add(node.name)
    for node in tree.body:
        targets = node.targets if isinstance(node, ast.Assign) else [node.target] if isinstance(node, ast.AnnAssign) else []
        names.update(t.id for t in targets if isinstance(t, ast.Name))
        if isinstance(node, ast.ClassDef):
            names.update(n.target.id for n in node.body if isinstance(n, ast.AnnAssign) and isinstance(n.target, ast.Name))
    return names


def used_names(test_code: str) -> set:
    """Identifiers a test file uses: names, attributes, keyword arguments and identifier-like strings (require(obj, "name"))."""
    used: set = set()
    for node in ast.walk(ast.parse(test_code)):
        if isinstance(node, ast.Name):
            used.add(node.id)
        elif isinstance(node, ast.Attribute):
            used.add(node.attr)
        elif isinstance(node, ast.keyword) and node.arg:
            used.add(node.arg)
        elif isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value.isidentifier():
            used.add(node.value)
    return used
