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
from src.generator import (
    Candidate, GenerationOutcome, estimate_difficulty, generate_track_a, generate_track_b, make_task_id, plan_track_a,
)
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
    from src.repo_source import git_head

    return git_head(repo)


def _previously_failed(logs_dir: Path, results_dir: Path) -> set:
    """Task ids that failed in earlier runs (repair log + last generation log); top-up rounds do not retry them."""
    failed: set = set()
    try:
        for line in (Path(logs_dir) / "repairs.jsonl").read_text(encoding="utf-8").splitlines():
            rec = json.loads(line)
            if not str(rec.get("outcome", "")).startswith("fixed"):
                failed.add(str(rec.get("task_id")))
    except (OSError, json.JSONDecodeError):
        pass
    try:
        log = json.loads((Path(results_dir) / "generation_log.json").read_text(encoding="utf-8"))
        records = [r for v in log.values() if isinstance(v, list) for r in v] if isinstance(log, dict) else []
        for rec in records:
            if isinstance(rec, dict) and rec.get("status") in ("discarded", "generation_error", "duplicate"):
                failed.add(str(rec.get("task_id")))
    except (OSError, json.JSONDecodeError, AttributeError):
        pass
    return failed


def repo_display_name(repo: Path) -> str:
    """'owner/name' from the git origin URL (clones live in folders named by commit), else the folder name."""
    import re

    def _git(*args: str) -> str:
        try:
            return subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, timeout=10).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            return ""

    top = _git("rev-parse", "--show-toplevel")
    is_root = bool(top) and Path(top).resolve() == Path(repo).resolve()   # not a folder inside another checkout
    url = _git("remote", "get-url", "origin") if is_root else ""
    m = re.search(r"[:/]([^/:]+)/([^/]+?)(?:\.git)?/?$", url) if url.startswith(("http://", "https://", "ssh://", "git@")) else None
    return f"{m.group(1)}/{m.group(2)}" if m else Path(repo).name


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

    validator = Validator(repo, box, settings.validation)
    bank = TaskBank(tasks_dir, settings.bank.similarity_threshold, layout=settings.package_layout)
    log_path = logs_dir / "repairs.jsonl"
    records: List[TaskRecord] = []
    t_generate = 0.0
    t_validate = 0.0
    gen = settings.generation
    saved: Dict[str, int] = {t: 0 for t in tracks}
    used_slots: List[str] = []
    model_name = settings.llm.model or getattr(llm.provider, "model", None) or llm.name
    head_sha = _git_head(repo)
    repo_name = repo_display_name(repo)
    topping_up = False
    if gen.max_rounds > 1 and "A" in tracks and tasks_dir.exists():
        # top-up mode: tasks already in the bank count toward n, and their slots are not generated again
        existing = {d.name for d in tasks_dir.iterdir() if d.is_dir() and d.name.startswith("a-")}
        if existing:
            def key(task_id: str) -> str:          # task id without its "-s<seed>" suffix
                return task_id.rsplit("-s", 1)[0]

            tried = {key(t) for t in _previously_failed(logs_dir, results_dir)}
            have = {key(t) for t in existing}
            all_slots = [pl.slot for pl in plan_track_a(index, llm, 10 ** 6, seed)]
            used_slots = [sl for sl in all_slots if key(make_task_id("A", sl, seed)) in have]
            skipped = [sl for sl in all_slots if key(make_task_id("A", sl, seed)) in tried - have]
            used_slots += skipped
            saved["A"] = len(existing)
            topping_up = True
            echo(f"  [bank] {len(existing)} Track A task(s) already saved; topping up to {n}"
                 + (f" (skipping {len(skipped)} slot(s) that failed in earlier runs)" if skipped else ""))

    def _validate_all(outcomes: List[GenerationOutcome]):
        total = len(outcomes)
        done_lock = threading.Lock()
        done = [0]

        def _validate_one(outcome: GenerationOutcome):
            if cancel_check and cancel_check():
                return outcome, None, 0.0
            if outcome.candidate is None:
                with done_lock:
                    done[0] += 1
                    report("validate", done[0], total, f"Done {done[0]}/{total}: {outcome.task_id} (generation error)")
                return outcome, None, 0.0
            start = time.monotonic()
            repaired = validate_with_repair(outcome.candidate, validator, llm, gen.max_repair_attempts, log_path)
            dur = time.monotonic() - start
            with done_lock:
                done[0] += 1
                state = "ok" if repaired.result.passed else f"failed {repaired.result.first_failure.name}"
                report("validate", done[0], total, f"Validated {done[0]}/{total}: {outcome.task_id} ({state})")
            return outcome, repaired, dur

        workers = min(3, total) if total > 1 else 1
        if workers > 1:
            with ThreadPoolExecutor(max_workers=workers) as pool:
                return list(pool.map(_validate_one, outcomes))
        return [_validate_one(o) for o in outcomes]

    cancelled = False
    for rnd in range(max(1, gen.max_rounds)):
        if cancelled or (cancel_check and cancel_check()):
            break
        want_a = n - saved.get("A", 0) if "A" in tracks else 0
        want_b = (n if rnd == 0 else 0) if "B" in tracks else 0     # Track B plans come from the mutator: one pass
        if want_a <= 0 and want_b <= 0:
            break
        t1 = time.monotonic()
        outcomes: List[GenerationOutcome] = []
        label = "" if rnd == 0 else f" (top-up round {rnd + 1})"
        if want_a > 0:
            k = max(want_a, int(round(want_a * max(1.0, gen.oversample))))
            report("generate", 0, k + want_b, f"Generating {k} Track A candidate(s){label}...")
            if rnd:
                echo(f"  [round {rnd + 1}] {saved.get('A', 0)}/{n} Track A task(s) saved; generating {k} more from unused slots")
            covered = sorted({sl.split(":")[0] for sl in used_slots}) if (rnd or saved.get("A")) else []
            outcomes += generate_track_a(index, llm, repo, k, seed, max_prompt_chars=gen.max_prompt_chars,
                                         exclude_slots=used_slots, prefer_new_modules=covered)
        if want_b > 0:
            if cancel_check and cancel_check():
                return []
            report("generate", len(outcomes), len(outcomes) + want_b, f"Generating {want_b} Track B candidate(s)...")
            outcomes += generate_track_b(index, llm, repo, want_b, seed, mode=gen.track_b_mode, box=box)
        t_generate += time.monotonic() - t1
        if not outcomes:
            break
        used_slots += [o.slot for o in outcomes if o.track == "A"]

        for outcome, repaired, dur in _validate_all(outcomes):
            if repaired is None and outcome.candidate is not None:
                echo("  [cancelled] stopping validation")
                cancelled = True
                break
            if outcome.candidate is None:
                records.append(TaskRecord(outcome.task_id, outcome.track, outcome.category, 0, "generation_error", "generation", 0, (outcome.error or "")[:200]))
                echo(f"  [gen-error] {outcome.task_id}: {(outcome.error or '').splitlines()[0][:160]}")
                continue
            t_validate += dur
            cand, result, attempts = repaired.candidate, repaired.result, repaired.attempts_used
            stage = stage_of(result)
            if not result.passed:
                failure = result.first_failure
                records.append(TaskRecord(cand.task_id, cand.track, cand.category, stage, "discarded", failure.name, attempts, failure.detail.splitlines()[0][:160]))
                echo(f"  [discarded] {cand.task_id}: {failure.name} after {attempts} repair attempt(s)")
                continue
            if saved.get(cand.track, 0) >= n:
                records.append(TaskRecord(cand.task_id, cand.track, cand.category, stage, "surplus", None, attempts, f"already {n} saved"))
                echo(f"  [surplus] {cand.task_id}: valid, but {n} {cand.track} task(s) are already saved")
                continue
            duplicate = bank.check_duplicate(cand)
            if duplicate:
                records.append(TaskRecord(cand.task_id, cand.track, cand.category, stage, "duplicate", "diversity", attempts, duplicate))
                echo(f"  [duplicate] {cand.task_id}: {duplicate}")
                continue
            meta = build_metadata(
                cand, result, attempts, dur, settings,
                packages=index.packages, provider=settings.llm.provider, model=model_name,
                base_commit=head_sha, repo_name=repo_name,
            )
            bank.save(
                cand,
                meta,
                base_commit=head_sha,
                created_with={"provider": settings.llm.provider, "model": model_name},
                seed=seed,
            )
            saved[cand.track] = saved.get(cand.track, 0) + 1
            records.append(TaskRecord(cand.task_id, cand.track, cand.category, 5, "saved", None, attempts))
            echo(f"  [saved] {cand.task_id:<52} {meta.difficulty.value:<7} repairs={attempts}")
    save_generation_log(results_dir, records, tracks, seed, merge=topping_up)
    from src.report import update_run_summary
    llm_key = f"{settings.llm.provider}:{settings.llm.model or llm.name}"
    update_run_summary(
        results_dir,
        timings={"analyze": t_analyze, "generate": t_generate, "validate": t_validate},
        llm_stats={llm_key: llm.stats},
        price_table=settings.llm.price_per_1m_tokens,
    )
    return records


def save_generation_log(results_dir: Path, records: List[TaskRecord], tracks: List[str], seed: int, merge: bool = False) -> None:
    """results/generation_log.json keeps the latest records per track so `report` can build the funnel.
    merge=True (top-up runs) adds to the earlier records, the newest record per task id winning."""
    results_dir.mkdir(parents=True, exist_ok=True)
    path = results_dir / "generation_log.json"
    data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    for track in tracks:
        new = [asdict(r) for r in records if r.track == track]
        if merge:
            ids = {r["task_id"] for r in new}
            new = [r for r in data.get(track, []) if isinstance(r, dict) and r.get("task_id") not in ids] + new
        data[track] = new
    data["seed"] = seed
    path.write_text(json.dumps(data, indent=2, sort_keys=True), encoding="utf-8")
