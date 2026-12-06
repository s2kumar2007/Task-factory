"""Service layer shared by the CLI (main.py) and the Streamlit web UI (dashboard/app.py)."""
from __future__ import annotations

import json
import os
import platform
import shutil
import subprocess
import threading
import time
import uuid
from dataclasses import asdict
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from src.analyzer import PreflightResult, detect_test_dir, run_preflight as _run_preflight
from src.bank import TaskBank
from src.evaluator import evaluate as _evaluate
from src.llm import PROVIDERS, LLMClient, api_key_env
from src.pipeline import FUNNEL_STAGES, funnel, run_generation
from src.repo_source import resolve_repo
from src.report import build_report as _build_report, funnel_counts, load_generation, update_run_summary
from src.sandbox import Sandbox, docker_available, run_pytest
from src.schemas import ROOT, Settings, load_settings
from src.validators import is_assertion_failure, load_task_dir

_JOB_LOCK = threading.Lock()
_JOBS: Dict[str, Dict[str, Any]] = {}
_CANCEL_EVENTS: Dict[str, threading.Event] = {}


def _resolve_dir(path: str | Path) -> Path:
    p = Path(path)
    return p if p.is_absolute() else ROOT / p


def load_local_env(env_path: Optional[Path] = None) -> None:
    """Load key=value pairs from git-ignored .env into os.environ if not already set."""
    p = env_path or (ROOT / ".env")
    if not p.exists():
        return
    for raw in p.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, _, v = line.partition("=")
        k, v = k.strip(), v.strip().strip('"').strip("'")
        if k and v and k not in os.environ:
            os.environ[k] = v


def save_provider_key(provider: str, api_key: str, persist_env: bool = True, env_path: Optional[Path] = None) -> str:
    """Store provider API key in os.environ (survives browser reloads) and optionally git-ignored .env."""
    env_var = api_key_env(provider)
    clean = api_key.strip()
    if not clean:
        os.environ.pop(env_var, None)
        return env_var
    os.environ[env_var] = clean
    if persist_env:
        p = env_path or (ROOT / ".env")
        lines: List[str] = []
        if p.exists():
            lines = [ln for ln in p.read_text(encoding="utf-8").splitlines() if not ln.strip().startswith(f"{env_var}=")]
        lines.append(f"{env_var}={clean}")
        p.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    return env_var


def environment_check(settings: Optional[Settings] = None, check_docker: bool = True) -> Dict[str, Any]:
    """Return runtime environment status (Python, git, Docker, API keys, sandbox mode, disk).

    `check_docker=False` skips the Docker probe (two `docker` CLI calls that can take 10-20 s on a cold
    Docker Desktop); `docker_available` is then None and `sandbox_mode` reflects the configured mode.
    """
    load_local_env()
    cfg = settings or load_settings()
    docker_ok: Optional[bool] = docker_available(cfg.sandbox.image) if check_docker else None
    if docker_ok is None:
        resolved_mode = cfg.sandbox.mode if cfg.sandbox.mode != "auto" else "local"
    else:
        sb = Sandbox.from_settings(cfg.sandbox)
        resolved_mode = sb.mode
    disk = shutil.disk_usage(ROOT)
    keys = {p: bool(os.environ.get(api_key_env(p))) for p in PROVIDERS if p != "mock"}
    return {
        "python_version": platform.python_version(),
        "git_available": shutil.which("git") is not None,
        "docker_available": docker_ok,
        "docker_image": cfg.sandbox.image,
        "sandbox_mode": resolved_mode,
        "provider_keys": keys,
        "disk_free_gb": round(disk.free / (1024 ** 3), 2),
    }


def local_repos(repos_dir: Optional[Path] = None) -> List[Dict[str, str]]:
    """Discover local example repositories (sub-folders of repos/ that contain Python code and tests).

    Returned as [{"name", "path"}] with `path` relative to the project root when possible, for the web UI's quick picks.
    """
    base = repos_dir or (ROOT / "repos")
    found: List[Dict[str, str]] = []
    if not base.is_dir():
        return found
    for d in sorted(p for p in base.iterdir() if p.is_dir() and not p.name.startswith((".", "_"))):
        if not any(d.rglob("*.py")) or detect_test_dir(d) is None:
            continue
        try:
            rel = d.resolve().relative_to(ROOT).as_posix()
        except ValueError:
            rel = str(d)
        found.append({"name": d.name, "path": rel})
    return found


def run_preflight(
    spec: str,
    ref: Optional[str] = None,
    settings: Optional[Settings] = None,
    install_deps: bool = True,
) -> PreflightResult:
    cfg = settings or load_settings()
    return _run_preflight(spec, workspace_dir=ROOT / "workspace", ref=ref, settings=cfg, install_deps=install_deps)


def list_tasks(tasks_dir: Optional[Path] = None, results_dir: Optional[Path] = None, settings: Optional[Settings] = None) -> List[Dict[str, Any]]:
    cfg = settings or load_settings()
    t_dir = tasks_dir or _resolve_dir(cfg.tasks_dir)
    r_dir = results_dir or _resolve_dir(cfg.results_dir)
    bank = TaskBank(t_dir, cfg.bank.similarity_threshold, layout=cfg.package_layout)
    eval_path = r_dir / "eval.json"
    measured = json.loads(eval_path.read_text(encoding="utf-8")).get("measured_difficulty", {}) if eval_path.exists() else {}
    rows: List[Dict[str, Any]] = []
    for d in bank.task_dirs():
        meta = bank.load_metadata(d)
        rows.append({
            "task_id": meta.task_id,
            "repo": meta.repo,
            "base_commit": meta.base_commit,
            "track": meta.track.value,
            "category": meta.category,
            "difficulty": meta.difficulty.value,
            "measured_difficulty": measured.get(meta.task_id, "n/a"),
            "target_files": meta.target_files,
            "provider": meta.provider,
            "model": meta.model,
            "bug_origin": meta.bug_origin,
            "mutation_score": meta.validation.mutation_score,
            "gates_passed": bool(meta.validation.gate_1_base_fail and meta.validation.gate_2_patch_pass and meta.validation.gate_3_regression_pass),
            "flaky_identical": meta.validation.flaky_runs_identical,
            "repair_attempts": meta.validation.repair_attempts_used,
        })
    return rows


def load_task_details(task_id: str, tasks_dir: Optional[Path] = None, settings: Optional[Settings] = None) -> Dict[str, Any]:
    cfg = settings or load_settings()
    t_dir = tasks_dir or _resolve_dir(cfg.tasks_dir)
    task_dir = t_dir / task_id
    if not task_dir.exists():
        raise FileNotFoundError(f"task not found: {task_id}")
    bank = TaskBank(t_dir, cfg.bank.similarity_threshold, layout=cfg.package_layout)
    meta = bank.load_metadata(task_dir)
    cand = load_task_dir(task_dir, layout=cfg.package_layout)
    toml_path = task_dir / cfg.package_layout.metadata_toml_file
    if not toml_path.exists():
        toml_path = task_dir / "task.toml"
    return {
        "metadata": json.loads(meta.model_dump_json()),
        "instruction": cand.prompt_md,
        "test_code": cand.test_code,
        "solution_patch": cand.solution_patch,
        "bug_patch": cand.setup_patch,
        "task_toml": toml_path.read_text(encoding="utf-8") if toml_path.exists() else "",
        "files": sorted(p.name for p in task_dir.iterdir() if p.is_file()),
    }


def run_demo(
    task_id: Optional[str] = None,
    repo_spec: Optional[str] = None,
    ref: Optional[str] = None,
    settings: Optional[Settings] = None,
) -> Dict[str, Any]:
    """Run the 4-step validation proof (base fail -> patch pass -> regression pass -> removed fail)."""
    t0 = time.monotonic()
    cfg = settings or load_settings()
    tasks_dir = _resolve_dir(cfg.tasks_dir)
    bank = TaskBank(tasks_dir, layout=cfg.package_layout)
    dirs = bank.task_dirs()
    if not dirs:
        raise FileNotFoundError(f"no saved tasks in {tasks_dir}; run `python main.py run-all --seed 42` first")
    task_dir = (tasks_dir / task_id) if task_id else dirs[0]
    if not task_dir.exists():
        raise FileNotFoundError(f"task not found: {task_dir}")
    task = load_task_dir(task_dir, layout=cfg.package_layout)
    repo = resolve_repo(repo_spec or cfg.repo, workspace_dir=ROOT / "workspace", ref=ref, settings=cfg.repo_source)
    box = Sandbox.from_settings(cfg.sandbox)
    test_dir = detect_test_dir(repo)

    steps: List[Dict[str, Any]] = []
    with box.workspace(repo, task.setup_patch or None) as work:
        (work / "test_task.py").write_text(task.test_code, encoding="utf-8", newline="\n")
        g1 = run_pytest(box, work, ["test_task.py"])
        kind = "assertion failure" if any(is_assertion_failure(i.message) for i in g1.issues) else "failure"
        steps.append({"name": "1. Base repo (before patch)", "passed": not g1.all_passed, "label": "FAIL" if not g1.all_passed else "PASS", "detail": f"{g1.failed} failed, {kind}"})

        applied = box.apply_patch(work, task.solution_patch)
        if not applied.ok:
            steps.append({"name": "2. Patched repo (Gate 2)", "passed": False, "label": "FAIL", "detail": applied.stderr.strip()})
            return {"task_id": task.task_id, "track": task.track, "steps": steps, "ok": False, "duration_sec": round(time.monotonic() - t0, 2)}

        g2 = run_pytest(box, work, ["test_task.py"])
        steps.append({"name": "2. Patched repo (Gate 2)", "passed": g2.all_passed, "label": "PASS" if g2.all_passed else "FAIL", "detail": f"{g2.passed} passed"})

        g3 = run_pytest(box, work, [test_dir] if test_dir and test_dir != "." else (), timeout_sec=box.regression_timeout_sec)
        steps.append({"name": "3. Existing suite (Gate 3)", "passed": g3.all_passed, "label": "PASS" if g3.all_passed else "FAIL", "detail": f"{g3.passed} passed"})

        rev_file = work.parent / f"rev-{uuid.uuid4().hex}.patch"
        rev_file.write_text(task.solution_patch if task.solution_patch.endswith("\n") else task.solution_patch + "\n", encoding="utf-8", newline="\n")
        rev = subprocess.run(["git", "apply", "-R", "--whitespace=nowarn", str(rev_file)], cwd=work, capture_output=True, text=True)
        rev_file.unlink(missing_ok=True)
        g_rev = run_pytest(box, work, ["test_task.py"])
        rev_ok = rev.returncode == 0 and not g_rev.all_passed
        steps.append({"name": "4. Patch removed (reverse)", "passed": rev_ok, "label": "FAIL" if rev_ok else "UNEXPECTED", "detail": f"{g_rev.failed} failed"})

    return {
        "task_id": task.task_id,
        "track": task.track,
        "files": sorted(p.name for p in task_dir.iterdir() if p.is_file()),
        "instruction_preview": "\n".join(task.prompt_md.splitlines()[:6]),
        "patch_headers": [l for l in task.solution_patch.splitlines() if l.startswith(("diff --git", "--- ", "+++ ", "@@ "))],
        "test_names": [l for l in task.test_code.splitlines() if l.startswith("def test_")][:5],
        "steps": steps,
        "ok": all(s["passed"] for s in steps),
        "duration_sec": round(time.monotonic() - t0, 2),
    }


def run_eval(
    models: List[str],
    repo_spec: Optional[str] = None,
    ref: Optional[str] = None,
    settings: Optional[Settings] = None,
    api_keys: Optional[Dict[str, str]] = None,
    echo: Callable[[str], None] = print,
) -> Dict[str, Any]:
    cfg = settings or load_settings()
    repo = resolve_repo(repo_spec or cfg.repo, workspace_dir=ROOT / "workspace", ref=ref, settings=cfg.repo_source)
    box = Sandbox.from_settings(cfg.sandbox)
    old_env: Dict[str, Optional[str]] = {}
    if api_keys:
        for prov, val in api_keys.items():
            if val:
                env_k = api_key_env(prov)
                old_env[env_k] = os.environ.get(env_k)
                os.environ[env_k] = val
    try:
        return _evaluate(models, _resolve_dir(cfg.tasks_dir), repo, box, cfg.seed, _resolve_dir(cfg.results_dir), echo=echo, price_table=cfg.llm.price_per_1m_tokens)
    finally:
        for env_k, prev in old_env.items():
            if prev is None:
                os.environ.pop(env_k, None)
            else:
                os.environ[env_k] = prev


def build_report(settings: Optional[Settings] = None) -> Path:
    cfg = settings or load_settings()
    t0 = time.monotonic()
    r_dir, t_dir, l_dir = _resolve_dir(cfg.results_dir), _resolve_dir(cfg.tasks_dir), _resolve_dir(cfg.logs_dir)
    _build_report(r_dir, t_dir, l_dir)
    update_run_summary(r_dir, timings={"report": time.monotonic() - t0})
    return _build_report(r_dir, t_dir, l_dir)


def publish_static_report(settings: Optional[Settings] = None, docs_dir: Optional[Path] = None) -> Path:
    """Copy self-contained report, charts, task pages, and results.json into docs/ for GitHub Pages."""
    cfg = settings or load_settings()
    r_dir, t_dir = _resolve_dir(cfg.results_dir), _resolve_dir(cfg.tasks_dir)
    out = docs_dir or (ROOT / "docs")
    out.mkdir(parents=True, exist_ok=True)
    report_path = r_dir / "report.html"
    if not report_path.exists():
        report_path = build_report(cfg)
    shutil.copy2(report_path, out / "index.html")
    for png in ("funnel.png", "diversity.png", "pass_at_1.png"):
        if (r_dir / png).exists():
            shutil.copy2(r_dir / png, out / png)
    (out / ".nojekyll").write_text("", encoding="utf-8")

    tasks_out = out / "tasks"
    if tasks_out.exists():
        shutil.rmtree(tasks_out)
    tasks_out.mkdir(parents=True, exist_ok=True)
    bank = TaskBank(t_dir, layout=cfg.package_layout)
    for d in bank.task_dirs():
        dest = tasks_out / d.name
        dest.mkdir(parents=True, exist_ok=True)
        for fname in (cfg.package_layout.instruction_file, cfg.package_layout.test_file, cfg.package_layout.solution_patch_file, cfg.package_layout.metadata_json_file, "prompt.md"):
            src_f = d / fname
            if src_f.exists():
                shutil.copy2(src_f, dest / fname)

    summary_data = {
        "funnel": funnel_counts(load_generation(r_dir)),
        "eval": json.loads((r_dir / "eval.json").read_text(encoding="utf-8")) if (r_dir / "eval.json").exists() else None,
        "run_summary": json.loads((r_dir / "run_summary.json").read_text(encoding="utf-8")) if (r_dir / "run_summary.json").exists() else None,
        "tasks": list_tasks(t_dir, r_dir, cfg),
    }
    (out / "results.json").write_text(json.dumps(summary_data, indent=2, sort_keys=True), encoding="utf-8", newline="\n")
    return out / "index.html"


def harbor_export(
    settings: Optional[Settings] = None,
    repo_spec: Optional[str] = None,
    ref: Optional[str] = None,
    run_validation: bool = True,
    echo: Callable[[str], None] = print,
) -> Dict[str, Any]:
    """Export saved feature tasks as Harbor packages and run the nop/oracle validation matrix.

    Returns {"packages": [...], "validation": [...], "cli": path|None, "out_dir": str}; validation rows are also
    written to <results_dir>/harbor_validation.json.
    """
    from src.harbor_export import export_harbor, find_harbor_cli, merge_validation, validate_packages

    cfg = settings or load_settings()
    repo = resolve_repo(repo_spec or cfg.repo, workspace_dir=ROOT / "workspace", ref=ref, settings=cfg.repo_source)
    out_dir = _resolve_dir(cfg.harbor.out_dir)
    feature_tracks = [t for t in cfg.generation.tracks if t == "A"] or ["A"]
    packages = export_harbor(_resolve_dir(cfg.tasks_dir), repo, out_dir, cfg.harbor, cfg.package_layout,
                             tracks=feature_tracks, echo=echo)
    result: Dict[str, Any] = {"packages": [p.name for p in packages], "validation": [], "cli": None, "out_dir": str(out_dir)}
    if run_validation and packages:
        cli = find_harbor_cli(cfg.harbor.cli, cfg.harbor.runner, cfg.harbor.runner_image, echo=echo)
        result["cli"] = cli
        if cli is None:
            echo('harbor CLI not found: pip install "harbor==0.25.*" (Python 3.12+) or set harbor.cli in the profile')
        else:
            rows = validate_packages(packages, _resolve_dir(cfg.harbor.jobs_dir), cli, echo=echo)
            result["validation"] = merge_validation(_resolve_dir(cfg.results_dir) / "harbor_validation.json", rows, out_dir)
    return result


def load_harbor_validation(settings: Optional[Settings] = None) -> List[Dict[str, Any]]:
    cfg = settings or load_settings()
    p = _resolve_dir(cfg.results_dir) / "harbor_validation.json"
    try:
        return json.loads(p.read_text(encoding="utf-8")) if p.exists() else []
    except (OSError, json.JSONDecodeError):
        return []


def list_profiles() -> List[str]:
    """Settings profiles available in config/ (relative paths), the default first."""
    found = sorted(p.relative_to(ROOT).as_posix() for p in (ROOT / "config").glob("*.yaml"))
    default = "config/settings.yaml"
    return ([default] if default in found else []) + [f for f in found if f != default]


# ----------------------------------------------------------------------------- background jobs
def _scrub(text: str, secrets: List[str]) -> str:
    out = text
    for s in secrets:
        if s:
            out = out.replace(s, "***")
    return out


def start_generation(options: Dict[str, Any]) -> str:
    """Start a background generation (+ optional eval/report) job. Only one running job at a time."""
    with _JOB_LOCK:
        for jid, j in _JOBS.items():
            if j["status"] == "running":
                raise RuntimeError(f"job {jid} is already running")
        job_id = uuid.uuid4().hex[:12]
        cancel_ev = threading.Event()
        _CANCEL_EVENTS[job_id] = cancel_ev
        _JOBS[job_id] = {
            "job_id": job_id,
            "status": "running",
            "stage": "starting",
            "progress": 0.0,
            "started_at": time.monotonic(),
            "elapsed_sec": 0.0,
            "eta_sec": None,
            "completed_tasks": 0,
            "total_tasks": 0,
            "detail": "Starting job...",
            "log_lines": [],
            "result": None,
            "error": None,
        }

    cfg = load_settings(_resolve_dir(options["config"])) if options.get("config") else load_settings()
    if options.get("repo"):
        cfg.repo = str(options["repo"])
    if options.get("provider"):
        cfg.llm.provider = str(options["provider"]).lower()
    if options.get("model"):
        cfg.llm.model = str(options["model"])
    if options.get("track_b_mode"):
        cfg.generation.track_b_mode = str(options["track_b_mode"])
    if options.get("seed") is not None:
        cfg.seed = int(options["seed"])
    if options.get("no_cache"):
        cfg.llm.cache = False
    if options.get("sandbox_mode"):
        cfg.sandbox.mode = str(options["sandbox_mode"])
    if options.get("flaky_runs") is not None:
        cfg.validation.flaky_runs = int(options["flaky_runs"])
    if options.get("mutation_count") is not None:
        cfg.validation.mutation_count = int(options["mutation_count"])

    api_key = options.get("api_key") or None
    if cfg.llm.provider != "mock" and not api_key and not os.environ.get(api_key_env(cfg.llm.provider)):
        raise RuntimeError(
            f"Missing API key for '{cfg.llm.provider}'. Save it in the web UI sidebar, "
            f"set {api_key_env(cfg.llm.provider)}, or choose 'mock' / a provider with a configured key."
        )
    secrets = [str(api_key)] if api_key else []
    track_opt = options.get("track")
    tracks = options.get("tracks") or (list(cfg.generation.tracks) if not track_opt else (["A", "B"] if track_opt == "both" else [track_opt]))
    harbor_on = bool(options.get("harbor", cfg.harbor.enabled))
    n = int(options.get("n", cfg.generation.n_per_track))
    seed = int(options.get("seed", cfg.seed))
    ref = options.get("ref")
    tasks_dir = Path(options["tasks_dir"]) if options.get("tasks_dir") else _resolve_dir(cfg.tasks_dir)
    results_dir = Path(options["results_dir"]) if options.get("results_dir") else _resolve_dir(cfg.results_dir)
    logs_dir = Path(options["logs_dir"]) if options.get("logs_dir") else _resolve_dir(cfg.logs_dir)
    clean_bank = bool(options.get("clean_bank", False))
    job_log = logs_dir / "jobs" / f"{job_id}.log"
    job_log.parent.mkdir(parents=True, exist_ok=True)

    def log(msg: str) -> None:
        clean = _scrub(str(msg), secrets)
        with _JOB_LOCK:
            _JOBS[job_id]["log_lines"].append(clean)
        with job_log.open("a", encoding="utf-8") as h:
            h.write(clean + "\n")

    def on_progress(stage: str, cur: int, total: int, detail: str) -> None:
        with _JOB_LOCK:
            job = _JOBS[job_id]
            elapsed = time.monotonic() - job["started_at"]
            job["elapsed_sec"] = round(elapsed, 1)
            job["stage"] = stage
            job["completed_tasks"] = cur
            job["total_tasks"] = total
            job["detail"] = _scrub(detail, secrets)
            if stage == "analyze":
                job["progress"] = 0.05
                job["eta_sec"] = None
            elif stage == "generate":
                job["progress"] = 0.15
                job["eta_sec"] = None
            elif stage == "validate":
                frac = (cur / total) if total > 0 else 0.0
                job["progress"] = round(0.15 + 0.75 * frac, 3)
                job["eta_sec"] = round((elapsed / cur) * (total - cur), 1) if cur > 0 and total > cur else 0.0
            elif stage == "report":
                job["progress"] = 0.92
                job["eta_sec"] = None
            elif stage == "harbor":
                job["progress"] = 0.95
                job["eta_sec"] = None

    def worker() -> None:
        try:
            on_progress("analyze", 0, 1, f"Preflight on {cfg.repo}...")
            log(f"[{job_id}] preflight on {cfg.repo}")
            pre = run_preflight(cfg.repo, ref=ref, settings=cfg)
            if not pre.ok or pre.resolved_path is None:
                raise RuntimeError("; ".join(f"{c.name}: {c.detail}" for c in pre.checks if not c.passed))
            if cancel_ev.is_set():
                with _JOB_LOCK:
                    _JOBS[job_id].update(status="cancelled", stage="cancelled", detail="Cancelled")
                return

            on_progress("generate", 0, n * len(tracks), f"Generating {n * len(tracks)} task(s)...")
            if clean_bank:
                for folder in (tasks_dir, results_dir):
                    if folder.exists():
                        for item in folder.iterdir():
                            if item.name != ".gitkeep":
                                shutil.rmtree(item) if item.is_dir() else item.unlink()
                rep_log = logs_dir / "repairs.jsonl"
                if rep_log.exists():
                    rep_log.unlink()
            box = Sandbox.from_settings(cfg.sandbox, python_exe=pre.python_exe)
            llm = LLMClient(cfg.llm.provider, cfg.llm.model, cache=cfg.llm.cache, api_key=api_key)
            records = run_generation(
                cfg, llm, box, pre.resolved_path, tasks_dir, results_dir, logs_dir, tracks, n, seed,
                echo=log, on_progress=on_progress, cancel_check=cancel_ev.is_set,
            )
            if cancel_ev.is_set():
                with _JOB_LOCK:
                    _JOBS[job_id].update(status="cancelled", stage="cancelled", detail="Cancelled")
                return

            on_progress("report", len(records), len(records), "Building report...")
            _build_report(results_dir, tasks_dir, logs_dir)
            counts = funnel(records)
            harbor_res = None
            if harbor_on and counts.get("saved", 0) and not cancel_ev.is_set():
                on_progress("harbor", 0, counts.get("saved", 0), "Exporting Harbor packages and running nop/oracle checks...")
                hcfg = cfg.model_copy(deep=True)
                hcfg.tasks_dir, hcfg.results_dir = str(tasks_dir), str(results_dir)
                try:
                    harbor_res = harbor_export(hcfg, repo_spec=cfg.repo, ref=ref, run_validation=cfg.harbor.run_validation, echo=log)
                except Exception as exc:  # export problems must not hide the generated tasks
                    log(f"[{job_id}] harbor export failed: {_scrub(str(exc), secrets)}")
                    harbor_res = {"error": _scrub(str(exc), secrets)}
            with _JOB_LOCK:
                elapsed = round(time.monotonic() - _JOBS[job_id]["started_at"], 1)
                _JOBS[job_id].update(
                    status="completed", stage="save", progress=1.0, elapsed_sec=elapsed, eta_sec=0.0,
                    detail=f"Completed: saved {counts.get('saved', 0)}/{counts.get('generated', 0)} tasks in {elapsed}s",
                    result={"funnel": counts, "llm_stats": llm.stats, "harbor": harbor_res},
                )
            log(f"[{job_id}] done: {counts}")
        except Exception as exc:
            err = _scrub(str(exc), secrets)
            log(f"[{job_id}] error: {err}")
            with _JOB_LOCK:
                elapsed = round(time.monotonic() - _JOBS[job_id]["started_at"], 1)
                _JOBS[job_id].update(status="failed", error=err, elapsed_sec=elapsed, eta_sec=0.0, detail=f"Failed: {err}")

    t = threading.Thread(target=worker, daemon=True)
    t.start()
    return job_id


def _snapshot(job: Dict[str, Any]) -> Dict[str, Any]:
    """Copy of a job record (caller must hold _JOB_LOCK)."""
    elapsed = round(time.monotonic() - job["started_at"], 1) if job["status"] == "running" else job["elapsed_sec"]
    return {**job, "elapsed_sec": elapsed, "log_lines": list(job["log_lines"])}


def get_job(job_id: str) -> Dict[str, Any]:
    with _JOB_LOCK:
        job = _JOBS.get(job_id)
        if job is None:
            raise KeyError(f"unknown job: {job_id}")
        return _snapshot(job)


def list_jobs() -> List[Dict[str, Any]]:
    """All jobs, oldest first. (_JOB_LOCK is not re-entrant, so this must not call get_job.)"""
    with _JOB_LOCK:
        return [_snapshot(j) for j in sorted(_JOBS.values(), key=lambda j: j["started_at"])]


def cancel_job(job_id: str) -> bool:
    """Ask a running job to stop. The worker marks it 'cancelled' once it has actually stopped."""
    with _JOB_LOCK:
        ev = _CANCEL_EVENTS.get(job_id)
        if ev is None:
            return False
        ev.set()
        if _JOBS[job_id]["status"] == "running":
            _JOBS[job_id]["detail"] = "Cancelling... finishing the current step"
        return True
