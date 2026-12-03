"""Generate -> validate (with repair) -> diversity filter -> save, and the funnel bookkeeping."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
import subprocess
import threading
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Callable, Dict, List, Optional

from src.analyzer import analyze_repo
from src.bank import TaskBank
from src.generator import Candidate, GenerationOutcome, estimate_difficulty, generate_track_a, generate_track_b
from src.healer import validate_with_repair
from src.llm import LLMClient
from src.sandbox import Sandbox
from src.schemas import Settings, TaskMetadata, Track, ValidationInfo
from src.validators import ValidationResult, Validator

FUNNEL_STAGES = ["generated", "gate1", "gate2", "gate3", "flaky_mutation", "saved"]


@dataclass
class TaskRecord:
    task_id: str
    track: str
    category: str
    final_stage: int            # 0 generated, 1 gate1, 2 gate2, 3 gate3, 4 extra checks, 5 saved
    status: str                 # saved | discarded | duplicate | generation_error
    failed_check: Optional[str] = None
    repair_attempts_used: int = 0
    note: str = ""


def stage_of(result: ValidationResult) -> int:
    if result.passed:
        return 4
    leading = 0
    for name in ("gate1", "gate2", "gate3"):
        gate = result.get(name)
        if gate is None or not gate.passed:
            break
        leading += 1
    return leading


def funnel(records: List[TaskRecord]) -> Dict[str, int]:
    return {name: sum(1 for r in records if r.final_stage >= i) for i, name in enumerate(FUNNEL_STAGES)}


def build_metadata(
    cand: Candidate, result: ValidationResult, attempts: int, seconds: float, settings: Settings,
    packages: Optional[List[str]] = None,
    provider: Optional[str] = None,
    model: Optional[str] = None,
    base_commit: str = "unknown",
    repo_name: Optional[str] = None,
) -> TaskMetadata:
    def passed(name: str) -> Optional[bool]:
        gate = result.get(name)
        return None if gate is None else gate.passed

    mutation = result.get("mutation")
    return TaskMetadata(
        task_id=cand.task_id, repo=repo_name or Path(settings.repo).name, base_commit=base_commit, track=Track(cand.track),
        difficulty=estimate_difficulty(cand.solution_patch, cand.test_code, packages=packages), category=cand.category,
        target_files=cand.target_files,
        provider=provider or settings.llm.provider,
        model=model or settings.llm.model or settings.llm.provider,
        bug_origin=cand.bug_origin,
        validation=ValidationInfo(
            gate_1_base_fail=passed("gate1"), gate_2_patch_pass=passed("gate2"), gate_3_regression_pass=passed("gate3"),
            repair_attempts_used=attempts, execution_time_sec=round(seconds, 2),
            mutation_score=getattr(mutation, "score", None) if mutation else None,
            flaky_runs_identical=passed("flaky"), interface_check_passed=passed("interface"),
        ),
    )


def _git_head(repo: Path) -> str:
    try:
        proc = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True, timeout=5)
        if proc.returncode == 0 and proc.stdout.strip():
            return proc.stdout.strip()
    except OSError:
        pass
    return "unknown"


def run_generation(
    settings: Settings, llm: LLMClient, box: Sandbox, repo: Path, tasks_dir: Path, results_dir: Path, logs_dir: Path,
    tracks: List[str], n: int, seed: int, echo: Callable[[str], None] = print,
    on_progress: Optional[Callable[[str, int, int, str], None]] = None,
    cancel_check: Optional[Callable[[], bool]] = None,
) -> List[TaskRecord]:
    def report(stage: str, cur: int, total: int, msg: str) -> None:
        if on_progress is not None:
            on_progress(stage, cur, total, msg)

    t0 = time.monotonic()
    report("analyze", 0, 1, f"Analyzing {repo.name} and running baseline tests...")
    index = analyze_repo(repo, box)
    t_analyze = time.monotonic() - t0
    if cancel_check and cancel_check():
        return []

    t1 = time.monotonic()
    outcomes: List[GenerationOutcome] = []
    if "A" in tracks:
        report("generate", 0, n * len(tracks), f"Generating {n} Track A candidate(s)...")
        outcomes += generate_track_a(index, llm, repo, n, seed, max_prompt_chars=settings.generation.max_prompt_chars)
    if "B" in tracks:
        if cancel_check and cancel_check():
            return []
        report("generate", len(outcomes), n * len(tracks), f"Generating {n} Track B candidate(s)...")
        outcomes += generate_track_b(index, llm, repo, n, seed, mode=settings.generation.track_b_mode, box=box)
    t_generate = time.monotonic() - t1

    validator = Validator(repo, box, settings.validation)
    bank = TaskBank(tasks_dir, settings.bank.similarity_threshold, layout=settings.package_layout)
    log_path = logs_dir / "repairs.jsonl"
    records: List[TaskRecord] = []
    t_validate = 0.0
    total_outcomes = len(outcomes)
    done_lock = threading.Lock()
    done_count = 0

    def _validate_one(outcome: GenerationOutcome):
        nonlocal done_count
        if cancel_check and cancel_check():
            return outcome, None, 0.0
        if outcome.candidate is None:
            with done_lock:
                done_count += 1
                report("validate", done_count, total_outcomes, f"Done {done_count}/{total_outcomes}: {outcome.task_id} (generation error)")
            return outcome, None, 0.0
        start = time.monotonic()
        repaired = validate_with_repair(outcome.candidate, validator, llm, settings.generation.max_repair_attempts, log_path)
        dur = time.monotonic() - start
        with done_lock:
            done_count += 1
            state = "ok" if repaired.result.passed else f"failed {repaired.result.first_failure.name}"
            report("validate", done_count, total_outcomes, f"Validated {done_count}/{total_outcomes}: {outcome.task_id} ({state})")
        return outcome, repaired, dur

    workers = min(3, total_outcomes) if total_outcomes > 1 else 1
    if workers > 1:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            validated = list(pool.map(_validate_one, outcomes))
    else:
        validated = [_validate_one(o) for o in outcomes]

    for outcome, repaired, dur in validated:
        if repaired is None and outcome.candidate is not None:
            echo("  [cancelled] stopping validation")
            break
        if outcome.candidate is None:
            records.append(TaskRecord(outcome.task_id, outcome.track, outcome.category, 0, "generation_error", "generation", 0, (outcome.error or "")[:200]))
            echo(f"  [gen-error] {outcome.task_id}: {outcome.error}")
            continue
        t_validate += dur
        cand, result, attempts = repaired.candidate, repaired.result, repaired.attempts_used
        stage = stage_of(result)
        if not result.passed:
            failure = result.first_failure
            records.append(TaskRecord(cand.task_id, cand.track, cand.category, stage, "discarded", failure.name, attempts, failure.detail.splitlines()[0][:160]))
            echo(f"  [discarded] {cand.task_id}: {failure.name} after {attempts} repair attempt(s)")
            continue
        duplicate = bank.check_duplicate(cand)
        if duplicate:
            records.append(TaskRecord(cand.task_id, cand.track, cand.category, stage, "duplicate", "diversity", attempts, duplicate))
            echo(f"  [duplicate] {cand.task_id}: {duplicate}")
            continue
        model_name = settings.llm.model or llm.name
        head_sha = _git_head(repo)
        meta = build_metadata(
            cand, result, attempts, dur, settings,
            packages=index.packages, provider=settings.llm.provider, model=model_name,
            base_commit=head_sha, repo_name=index.repo,
        )
        bank.save(
            cand,
            meta,
            base_commit=head_sha,
            created_with={"provider": settings.llm.provider, "model": model_name},
            seed=seed,
        )
        records.append(TaskRecord(cand.task_id, cand.track, cand.category, 5, "saved", None, attempts))
        echo(f"  [saved] {cand.task_id:<52} {meta.difficulty.value:<7} repairs={attempts}")
    save_generation_log(results_dir, records, tracks, seed)
    from src.report import update_run_summary
    llm_key = f"{settings.llm.provider}:{settings.llm.model or llm.name}"
    update_run_summary(
        results_dir,
        timings={"analyze": t_analyze, "generate": t_generate, "validate": t_validate},
        llm_stats={llm_key: llm.stats},
        price_table=settings.llm.price_per_1m_tokens,
    )
    return records


def save_generation_log(results_dir: Path, records: List[TaskRecord], tracks: List[str], seed: int) -> None:
    """results/generation_log.json keeps the latest records per track so `report` can build the funnel."""
    results_dir.mkdir(parents=True, exist_ok=True)
    path = results_dir / "generation_log.json"
    data = json.loads(path.read_text()) if path.exists() else {}
    for track in tracks:
        data[track] = [asdict(r) for r in records if r.track == track]
    data["seed"] = seed
    path.write_text(json.dumps(data, indent=2, sort_keys=True))
