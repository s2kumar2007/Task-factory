"""Validation gates for generated tasks.

Gate 1: test_task.py must FAIL on the base repo, with an assertion failure (not import/syntax/collection errors).
Gate 2: after solution.patch, test_task.py must PASS.
Gate 3: after solution.patch, the repo's existing tests must PASS.
(Flakiness, mutation score and interface checks are added further down.)
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional

from src.generator import Candidate
from src.sandbox import PytestResult, Sandbox, run_pytest
from src.schemas import ValidationSettings

REGRESSION_TARGET = "tests"
ASSERTION_PREFIXES = ("assert", "AssertionError", "Failed:")   # plain assert, assert with message, pytest.fail / DID NOT RAISE


@dataclass
class GateResult:
    name: str            # gate1 | gate2 | gate3 | flaky | mutation | interface
    passed: bool
    detail: str          # what a human (or the repair LLM) needs to see when it fails
    duration_sec: float = 0.0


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


def load_task_dir(path: Path, task_id: Optional[str] = None) -> Candidate:
    """Read prompt.md / solution.patch / test_task.py (and bug.patch for Track B) from a task folder."""
    path = Path(path)
    setup = path / "bug.patch"
    return Candidate(
        task_id=task_id or path.name, track="B" if setup.exists() else "A", category="", slot="", target_files=[],
        prompt_md=(path / "prompt.md").read_text(), solution_patch=(path / "solution.patch").read_text(),
        test_code=(path / "test_task.py").read_text(), setup_patch=setup.read_text() if setup.exists() else "",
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
            (work / "test_task.py").write_text(task.test_code)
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
            bad = [i for i in res.issues if i.kind == "failure" and not is_assertion_failure(i.message)]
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
        with self.box.workspace(self.repo, task.setup_patch or None) as work:
            applied = self.box.apply_patch(work, task.solution_patch)
            if not applied.ok:
                return GateResult("gate3", False, f"git apply failed: {applied.stderr.strip()}", time.monotonic() - start)
            res = run_pytest(self.box, work, [REGRESSION_TARGET])
        ok = res.all_passed
        detail = f"{res.passed} existing test(s) still pass" if ok else f"existing tests fail after the patch:\n{res.tail()}"
        return GateResult("gate3", ok, detail, time.monotonic() - start)

    def run_gates(self, task: Candidate) -> ValidationResult:
        """Run gates 1-3 in order and stop at the first failure."""
        result = ValidationResult()
        for gate in (self.gate1, self.gate2, self.gate3):
            result.gates.append(gate(task))
            if not result.gates[-1].passed:
                break
        return result

    def validate_all(self, task: Candidate) -> ValidationResult:
        """Everything that must hold before a task is saved (gates 1-3; extra checks are added in a later phase)."""
        return self.run_gates(task)
