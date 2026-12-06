"""Benchmark: give a model only prompt.md plus relevant repo files, apply its patch in a fresh sandbox,
run the hidden tests and the regression suite, and record pass/fail with the failure type."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Callable, Dict, List


from src.analyzer import detect_test_dir, source_files
from src.bank import TaskBank
from src.llm import LLMClient, LLMError
from src.sandbox import Sandbox, make_diff, patch_paths, run_pytest
from src.schemas import EvalRecord, LLMOutputError, TaskMetadata

TOP_K_FILES = 4
FORBIDDEN = ("tests/", "test/", "test_task.py", "conftest.py", "pytest.ini")

SYSTEM_SOLVE = """You are an expert Python engineer. You get a task description and some files of a repository.
Reply with ONE JSON object and nothing else: either {"patch": "<unified git diff>"} that applies with `git apply`,
or {"files": {"<path>": "<complete new file content>"}}. Do not modify tests."""


def relevant_files(work: Path, prompt: str, k: int = TOP_K_FILES) -> Dict[str, str]:
    """The k source files most similar to the task description (TF-IDF), as path -> content."""
    files = {p.relative_to(work).as_posix(): p.read_text(encoding="utf-8") for p in source_files(work) if p.name != "__init__.py"}
    if len(files) <= k:
        return files
    paths = sorted(files)
    from sklearn.feature_extraction.text import TfidfVectorizer  # lazy: sklearn import costs ~3s
    from sklearn.metrics.pairwise import cosine_similarity
    matrix = TfidfVectorizer(stop_words="english", token_pattern=r"[A-Za-z_]{3,}").fit_transform([prompt] + [files[p] for p in paths])
    sims = cosine_similarity(matrix[0], matrix[1:])[0]
    ranked = sorted(zip(sims, paths), key=lambda x: (-x[0], x[1]))[:k]
    return {p: files[p] for _, p in ranked}


def solve_task(client: LLMClient, task_dir: Path, repo: Path, box: Sandbox, seed: int) -> EvalRecord:
    meta = TaskMetadata.model_validate_json((task_dir / "metadata.json").read_text(encoding="utf-8"))
    setup = (task_dir / "bug.patch").read_text(encoding="utf-8") if (task_dir / "bug.patch").exists() else None
    prompt = (task_dir / "prompt.md").read_text(encoding="utf-8")

    def record(passed: bool, failure: str = None) -> EvalRecord:
        return EvalRecord(task_id=meta.task_id, model=client.name, track=meta.track, difficulty=meta.difficulty, passed=passed, failure_type=failure)

    with box.workspace(repo, setup) as work:
        shown = relevant_files(work, prompt)
        user = f"# Task\n{prompt}\n\n# Repository files\n" + "\n".join(f"## {p}\n```python\n{c}```" for p, c in shown.items())
        context = {"task_id": meta.task_id, "difficulty": meta.difficulty.value, "task_dir": str(task_dir), "seed": seed}
        try:
            reply = client.complete_json("solve", SYSTEM_SOLVE, user, context)
        except (LLMError, LLMOutputError):
            return record(False, "model_error")
        if isinstance(reply.get("files"), dict) and not reply.get("patch"):
            patch = "".join(make_diff(path, (work / path).read_text(encoding="utf-8") if (work / path).exists() else None, str(text))
                            for path, text in reply["files"].items())
        else:
            patch = str(reply.get("patch") or "")
        if not patch.strip():
            return record(False, "empty_patch")
        if any(path.startswith(FORBIDDEN) or path in FORBIDDEN for path in patch_paths(patch)):
            return record(False, "forbidden_path")
        if not box.apply_patch(work, patch).ok:
            return record(False, "patch_apply_error")
        (work / "test_task.py").write_text((task_dir / "test_task.py").read_text(encoding="utf-8"), encoding="utf-8", newline="\n")
        hidden = run_pytest(box, work, ["test_task.py"])
        if hidden.timed_out:
            return record(False, "timeout")
        if not hidden.all_passed:
            return record(False, "hidden_test_failure")
        test_dir = detect_test_dir(repo)
        regression = run_pytest(box, work, [test_dir] if test_dir and test_dir != "." else (), timeout_sec=box.regression_timeout_sec)
        if regression.timed_out:
            return record(False, "timeout")
        if not regression.all_passed:
            return record(False, "regression_failure")
    return record(True)


def summarize(records: List[EvalRecord]) -> Dict[str, object]:
    def rate(rows: List[EvalRecord]) -> Dict[str, object]:
        return {"n": len(rows), "passed": sum(r.passed for r in rows), "pass_at_1": round(sum(r.passed for r in rows) / len(rows), 3) if rows else None}

    models: Dict[str, object] = {}
    for model in sorted({r.model for r in records}):
        rows = [r for r in records if r.model == model]
        failures: Dict[str, int] = {}
        for r in rows:
            if r.failure_type:
                failures[r.failure_type] = failures.get(r.failure_type, 0) + 1
        models[model] = {
            **rate(rows),
            "by_difficulty": {d: rate([r for r in rows if r.difficulty.value == d]) for d in ("easy", "medium", "hard") if any(r.difficulty.value == d for r in rows)},
            "by_track": {t: rate([r for r in rows if r.track.value == t]) for t in ("A", "B") if any(r.track.value == t for r in rows)},
            "failure_types": dict(sorted(failures.items())),
        }
    return models


def compute_measured_difficulty(records: List[EvalRecord]) -> Dict[str, str]:
    """Compute measured difficulty per task across real (non-mock) evaluated models."""
    real_models = sorted({r.model for r in records if not r.model.startswith("mock")})
    if not real_models:
        return {}
    measured: Dict[str, str] = {}
    for tid in sorted({r.task_id for r in records}):
        solved = sum(1 for r in records if r.task_id == tid and not r.model.startswith("mock") and r.passed)
        if solved == 0:
            measured[tid] = "hard"
        elif solved == len(real_models):
            measured[tid] = "easy"
        else:
            measured[tid] = "medium"
    return measured


def evaluate(models: List[str], tasks_dir: Path, repo: Path, box: Sandbox, seed: int, results_dir: Path,
             echo: Callable[[str], None] = print, price_table: Dict[str, Dict[str, float]] = None) -> Dict[str, object]:
    from concurrent.futures import ThreadPoolExecutor
    import time
    from src.report import update_run_summary

    t0 = time.monotonic()
    task_dirs = TaskBank(tasks_dir).task_dirs()
    if not task_dirs:
        raise SystemExit(f"no tasks found in {tasks_dir}; run `python main.py generate` first")
    records: List[EvalRecord] = []
    llm_stats: Dict[str, Dict[str, int]] = {}
    for spec in models:
        client = LLMClient.from_spec(spec)
        if len(task_dirs) > 1:
            with ThreadPoolExecutor(max_workers=min(4, len(task_dirs))) as pool:
                rows = list(pool.map(lambda d: solve_task(client, d, repo, box, seed), task_dirs))
        else:
            rows = [solve_task(client, d, repo, box, seed) for d in task_dirs]
        records += rows
        llm_stats[spec] = client.stats
        echo(f"  {client.name:<14} Pass@1 = {sum(r.passed for r in rows)}/{len(rows)}")
    output = {
        "seed": seed,
        "n_tasks": len(task_dirs),
        "models": summarize(records),
        "measured_difficulty": compute_measured_difficulty(records),
        "records": [json.loads(r.model_dump_json()) for r in records],
    }
    results_dir.mkdir(parents=True, exist_ok=True)
    (results_dir / "eval.json").write_text(json.dumps(output, indent=2, sort_keys=True), encoding="utf-8")
    update_run_summary(results_dir, timings={"eval": time.monotonic() - t0}, llm_stats=llm_stats, price_table=price_table)
    return output
