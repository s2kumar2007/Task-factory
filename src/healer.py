"""Repair loop: when a gate fails, send the failure back to the LLM for a corrected bundle (max 2 attempts)."""
from __future__ import annotations

import json
import threading
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Optional

from src.generator import SYSTEM_A, SYSTEM_B, Candidate, clean_prompt_md, finalize_test_code, resolve_solution_patch, validate_llm_bundle
from src.llm import LLMClient, LLMError
from src.sandbox import patch_paths
from src.schemas import BugReportBundle, LLMOutputError, TaskBundle
from src.validators import ValidationResult, Validator


@dataclass
class RepairOutcome:
    candidate: Candidate
    result: ValidationResult
    attempts_used: int


def build_repair_prompt(cand: Candidate, gate: str, error: str, repo: Optional[Path] = None, max_chars: int = 60000) -> str:
    previous = {"prompt_md": cand.prompt_md, "test_code": cand.test_code}
    originals = ""
    if cand.track == "A":
        previous["solution_patch"] = cand.solution_patch
        guidance = (
            'Return a corrected JSON object. Prefer "solution_edits": [{"path": "<file>", "search": "<exact unique text from the file>", '
            '"replace": "<new text>"}] (or "solution_files" with complete file contents) instead of "solution_patch". '
            "Fix the problem named in the error; keep what was correct. Edits apply to the ORIGINAL files shown above "
            "(not to your previous version): copy every `search` text from them verbatim."
        )
        budget = max_chars
        for rel in cand.target_files if repo is not None else []:
            f = Path(repo) / rel
            if f.is_file() and budget > 0:
                text = f.read_text(encoding="utf-8", errors="replace")[:budget]
                budget -= len(text)
                originals += f"Original `{rel}` (before any change):\n```python\n{text}\n```\n\n"
    else:
        guidance = "Return a corrected JSON object with the same keys. Fix the problem named in the error; keep what was correct."
    return (
        f"Your previous answer failed validation at {gate}.\n\nError output:\n{error[-2500:]}\n\n"
        f"Previous answer:\n{json.dumps(previous, indent=1)}\n\n"
        f"{originals}"
        f"{guidance}"
    )


def request_repair(cand: Candidate, gate: str, error: str, llm: LLMClient, attempt: int, repo: Optional[Path] = None) -> Candidate:
    """Ask the LLM for a corrected bundle. Raises LLMError / LLMOutputError if the reply is unusable."""
    context = {**cand.context, "attempt": attempt, "gate": gate, "error": error[:2000]}
    system = SYSTEM_A if cand.track == "A" else SYSTEM_B
    raw = llm.complete_json("repair", system, build_repair_prompt(cand, gate, error, repo), context)
    if cand.track == "A":
        bundle = validate_llm_bundle(raw, TaskBundle)
        repo_path = repo or Path(str(cand.context.get("repo", ".")))
        solution_patch = resolve_solution_patch(repo_path, bundle)
        return replace(cand, prompt_md=clean_prompt_md(bundle.prompt_md), solution_patch=solution_patch,
                       target_files=patch_paths(solution_patch), test_code=finalize_test_code(bundle.test_code, repo_path))
    bundle = validate_llm_bundle(raw, BugReportBundle)   # Track B: the patch comes from the mutator and never changes
    return replace(cand, prompt_md=clean_prompt_md(bundle.prompt_md), test_code=finalize_test_code(bundle.test_code, repo))


_REPAIR_LOG_LOCK = threading.Lock()


def log_repair(path: Optional[Path], record: dict) -> None:
    if path is None:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with _REPAIR_LOG_LOCK:
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, sort_keys=True) + "\n")


def validate_with_repair(
    cand: Candidate, validator: Validator, llm: LLMClient, max_attempts: int = 2, log_path: Optional[Path] = None,
) -> RepairOutcome:
    """Validate; on failure repair and revalidate up to `max_attempts` times. The caller discards if still failing."""
    result = validator.validate_all(cand)
    attempts = 0
    while not result.passed and attempts < max_attempts:
        attempts += 1
        failure = result.first_failure
        record = {"task_id": cand.task_id, "track": cand.track, "attempt": attempts, "gate": failure.name, "error": failure.detail[:500]}
        try:
            cand = request_repair(cand, failure.name, failure.detail, llm, attempts, repo=validator.repo)
        except (LLMError, LLMOutputError) as exc:
            log_repair(log_path, {**record, "outcome": "unusable_reply", "reply_error": str(exc)[:200]})
            continue
        result = validator.validate_all(cand)
        again = result.first_failure
        log_repair(log_path, {**record, "outcome": "fixed" if result.passed else f"still_failing_{again.name}"})
    return RepairOutcome(cand, result, attempts)
