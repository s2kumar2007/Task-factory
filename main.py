"""coding-task-factory CLI: analyze | generate | validate | eval | report | run-all."""
import argparse
import json
import sys
from pathlib import Path

from src.analyzer import analyze_repo, check_no_hardcoding, run_preflight
from src.llm import LLMClient, LLMError, list_provider_models
from src.repo_source import RepoSourceError, resolve_repo
from src.sandbox import Sandbox
from src.validators import Validator, load_task_dir
from src.schemas import ROOT, Settings, load_settings


def make_sandbox(settings: Settings) -> Sandbox:
    s = settings.sandbox
    return Sandbox(mode=s.mode, image=s.image, timeout_sec=s.timeout_sec, memory=s.memory)


def make_llm(settings: Settings) -> LLMClient:
    return LLMClient(settings.llm.provider, settings.llm.model, cache=settings.llm.cache)


def resolve(path: str) -> Path:
    p = Path(path)
    return p if p.is_absolute() else ROOT / p


def resolve_target_repo(args, settings: Settings) -> Path:
    return resolve_repo(
        settings.repo,
        workspace_dir=ROOT / "workspace",
        ref=getattr(args, "ref", None),
        settings=settings.repo_source,
    )


def cmd_analyze(args, settings: Settings) -> int:
    box = make_sandbox(settings)
    index = analyze_repo(resolve_target_repo(args, settings), box)
    out = resolve(settings.results_dir)
    out.mkdir(parents=True, exist_ok=True)
    (out / "repo_index.json").write_text(index.model_dump_json(indent=2))
    print(f"repo: {index.repo}   sandbox mode: {box.mode}")
    for m in index.modules:
        flag = f"  [EXCLUDED: {m.exclusion_reason}]" if m.excluded else ""
        n_methods = sum(len(c.methods) for c in m.classes)
        print(f"  {m.path:<22} {m.line_count:>4} lines  {len(m.functions):>2} functions  {len(m.classes)} classes / {n_methods} methods{flag}")
    b = index.baseline
    print(f"baseline tests: {b.passed} passed, {b.failed} failed, {b.errors} errors; excluded modules: {b.excluded_modules or 'none'}")
    return 0 if b.ok else 1


def cmd_preflight(args, settings: Settings) -> int:
    res = run_preflight(settings.repo, ref=getattr(args, "ref", None), settings=settings, install_deps=not getattr(args, "no_install", False))
    print(f"preflight: {res.repo}")
    for c in res.checks:
        print(f"  [{'PASS' if c.passed else 'FAIL'}] {c.name:<16} {c.detail}")
    return 0 if res.ok else 1


def cmd_generate(args, settings: Settings) -> int:
    from src.pipeline import FUNNEL_STAGES, funnel, run_generation

    pre = run_preflight(settings.repo, ref=getattr(args, "ref", None), settings=settings)
    if not pre.ok or pre.resolved_path is None:
        for c in pre.checks:
            if not c.passed:
                print(f"preflight failed [{c.name}]: {c.detail}", file=sys.stderr)
        return 1
    box = Sandbox(mode=settings.sandbox.mode, image=settings.sandbox.image, timeout_sec=settings.sandbox.timeout_sec,
                  memory=settings.sandbox.memory, python_exe=pre.python_exe)
    llm = make_llm(settings)
    tracks = ["A", "B"] if args.track == "both" else [args.track]
    print(f"generating {args.n} task(s) per track {tracks} with seed {args.seed} (llm: {llm.name}, sandbox: {box.mode})")
    records = run_generation(settings, llm, box, pre.resolved_path, resolve(settings.tasks_dir),
                             resolve(settings.results_dir), resolve(settings.logs_dir), tracks, args.n, args.seed)
    counts = funnel(records)
    print("funnel: " + " -> ".join(f"{name} {counts[name]}" for name in FUNNEL_STAGES))
    s = llm.stats
    print(f"llm stats: calls={s['calls']} cache_hits={s['cache_hits']} cache_misses={s['cache_misses']} "
          f"tokens={s['prompt_tokens']}+{s['completion_tokens']}")
    return 0


def cmd_eval(args, settings: Settings) -> int:
    from src.evaluator import evaluate

    models = [x.strip() for x in args.models.split(",") if x.strip()]
    box = make_sandbox(settings)
    print(f"evaluating {models} on the saved tasks (sandbox: {box.mode})")
    out = evaluate(models, resolve(settings.tasks_dir), resolve_target_repo(args, settings), box, settings.seed,
                   resolve(settings.results_dir), price_table=settings.llm.price_per_1m_tokens)
    for name, stats in out["models"].items():
        by_d = ", ".join(f"{d} {s['passed']}/{s['n']}" for d, s in stats["by_difficulty"].items())
        by_t = ", ".join(f"track {t} {s['passed']}/{s['n']}" for t, s in stats["by_track"].items())
        print(f"  {name:<12} Pass@1 {stats['pass_at_1']:.2f}  [{by_d}]  [{by_t}]  failures: {stats['failure_types'] or 'none'}")
    print(f"saved {resolve(settings.results_dir) / 'eval.json'}")
    return 0


def cmd_report(args, settings: Settings) -> int:
    import time
    from src.report import build_report, update_run_summary

    t0 = time.monotonic()
    out = build_report(resolve(settings.results_dir), resolve(settings.tasks_dir), resolve(settings.logs_dir))
    update_run_summary(resolve(settings.results_dir), timings={"report": time.monotonic() - t0})
    out = build_report(resolve(settings.results_dir), resolve(settings.tasks_dir), resolve(settings.logs_dir))
    print(f"wrote {out}")
    return 0


def cmd_run_all(args, settings: Settings) -> int:
    """Fresh bank -> generate both tracks (validate + repair + save) -> benchmark -> report."""
    import shutil

    from src.report import final_summary

    settings.seed = args.seed
    for folder in (resolve(settings.tasks_dir), resolve(settings.results_dir), resolve(settings.logs_dir)):
        if folder.exists():
            for item in folder.iterdir():
                if item.name != ".gitkeep":
                    shutil.rmtree(item) if item.is_dir() else item.unlink()
    n = args.n or settings.generation.n_per_track
    ref = getattr(args, "ref", None)
    if cmd_generate(argparse.Namespace(track="both", n=n, seed=args.seed, ref=ref), settings) != 0:
        return 1
    cmd_eval(argparse.Namespace(models="mock-weak,mock-medium,mock-strong", ref=ref), settings)
    cmd_report(args, settings)
    print(final_summary(resolve(settings.results_dir), resolve(settings.tasks_dir)))
    return 0


def cmd_validate(args, settings: Settings) -> int:
    task_dir = resolve(args.task) if not Path(args.task).exists() else Path(args.task).resolve()
    task = load_task_dir(task_dir, layout=settings.package_layout)
    validator = Validator(resolve_target_repo(args, settings), make_sandbox(settings), settings.validation)
    result = validator.run_gates(task)
    if result.passed:
        result = validator.validate_all(task)
    for gate in result.gates:
        print(f"  {gate.name:<9} {'PASS' if gate.passed else 'FAIL'}  ({gate.duration_sec:.1f}s)  {gate.detail.splitlines()[0]}")
    if not result.passed:
        print(f"\n{result.first_failure.detail}")
    print(f"\n{task.task_id}: {'VALID' if result.passed else 'INVALID'}")
    return 0 if result.passed else 1


def cmd_check_hardcoding(args, settings: Settings) -> int:
    violations = check_no_hardcoding()
    if violations:
        for v in violations:
            print(f"  {v}")
        print(f"FAIL ({len(violations)} repo-specific string(s) found in src/)")
        return 1
    print("PASS (no repo-specific strings in src/ outside mock_library.py)")
    return 0


def cmd_list_models(args, settings: Settings) -> int:
    try:
        models = list_provider_models(args.provider)
    except LLMError as exc:
        print(f"cannot list models: {exc}")
        return 1
    for m in models:
        print(m)
    return 0


def cmd_demo(args, settings: Settings) -> int:
    import subprocess
    import time
    import uuid
    from src.analyzer import detect_test_dir
    from src.bank import TaskBank
    from src.report import funnel_counts, load_generation
    from src.sandbox import run_pytest
    from src.validators import is_assertion_failure, load_task_dir

    t0 = time.monotonic()
    tasks_dir = resolve(settings.tasks_dir)
    bank = TaskBank(tasks_dir)
    dirs = bank.task_dirs()
    if not dirs:
        print(f"no saved tasks in {tasks_dir}; run `python main.py run-all --seed 42` first")
        return 1
    task_dir = (tasks_dir / args.task) if args.task else dirs[0]
    if not task_dir.exists():
        print(f"task not found: {task_dir}")
        return 1

    task = load_task_dir(task_dir)
    repo = resolve_target_repo(args, settings)
    box = make_sandbox(settings)
    test_dir = detect_test_dir(repo)

    print("=" * 64)
    print(f"LIVE DEMO: {task.task_id}  (track {task.track})")
    print("=" * 64)
    files_list = sorted(p.name for p in task_dir.iterdir() if p.is_file())
    print(f"Package files: {', '.join(files_list)}")
    print("\n--- Instruction (preview) ---")
    print("\n".join(task.prompt_md.splitlines()[:6]))
    print("\n--- Patch headers ---")
    for line in task.solution_patch.splitlines():
        if line.startswith(("diff --git", "--- ", "+++ ", "@@ ")):
            print(f"  {line}")
    print("\n--- Test preview ---")
    test_lines = [l for l in task.test_code.splitlines() if l.startswith("def test_")]
    print("  " + ", ".join(test_lines[:5]))

    print("\n--- Validation proof (base -> patch -> regression -> removed) ---")
    with box.workspace(repo, task.setup_patch or None) as work:
        (work / "test_task.py").write_text(task.test_code, encoding="utf-8", newline="\n")
        g1 = run_pytest(box, work, ["test_task.py"])
        kind = "assertion failure" if any(is_assertion_failure(i.message) for i in g1.issues) else "failure"
        print(f"  1. Base repo (before patch):  {'FAIL' if not g1.all_passed else 'PASS'} ({g1.failed} failed, {kind})")

        applied = box.apply_patch(work, task.solution_patch)
        if not applied.ok:
            print(f"  2. Apply reference patch:     FAIL ({applied.stderr.strip()})")
            return 1
        g2 = run_pytest(box, work, ["test_task.py"])
        print(f"  2. Patched repo (Gate 2):     {'PASS' if g2.all_passed else 'FAIL'} ({g2.passed} passed)")

        g3 = run_pytest(box, work, [test_dir] if test_dir and test_dir != "." else ())
        print(f"  3. Existing suite (Gate 3):   {'PASS' if g3.all_passed else 'FAIL'} ({g3.passed} passed)")

        rev_file = work.parent / f"rev-{uuid.uuid4().hex}.patch"
        rev_file.write_text(task.solution_patch if task.solution_patch.endswith("\n") else task.solution_patch + "\n", encoding="utf-8", newline="\n")
        rev = subprocess.run(["git", "apply", "-R", "--whitespace=nowarn", str(rev_file)], cwd=work, capture_output=True, text=True)
        rev_file.unlink(missing_ok=True)
        g_rev = run_pytest(box, work, ["test_task.py"])
        print(f"  4. Patch removed (reverse):   {'FAIL' if rev.returncode == 0 and not g_rev.all_passed else 'UNEXPECTED'} ({g_rev.failed} failed)")

    results_dir = resolve(settings.results_dir)
    records = load_generation(results_dir)
    if records:
        counts = funnel_counts(records)
        print("\n--- Funnel ---")
        print("  " + " -> ".join(f"{k}: {v}" for k, v in counts.items()))
    eval_path = results_dir / "eval.json"
    if eval_path.exists():
        ev = json.loads(eval_path.read_text(encoding="utf-8"))
        print("\n--- Pass@1 ---")
        for m, st in ev.get("models", {}).items():
            print(f"  {m:<16} {st['pass_at_1']:.2f} ({st['passed']}/{st['n']})")
    print(f"\nReport: {results_dir / 'report.html'}")
    print(f"Demo finished in {time.monotonic() - t0:.1f}s")
    ok = (not g1.all_passed) and g2.all_passed and g3.all_passed and (not g_rev.all_passed)
    return 0 if ok else 1


def cmd_export_tasks(args, settings: Settings) -> int:
    from src.bank import export_tasks

    out_dir = resolve(args.out) if not Path(args.out).is_absolute() else Path(args.out)
    out_jsonl = export_tasks(
        resolve(settings.tasks_dir),
        resolve_target_repo(args, settings),
        make_sandbox(settings),
        out_dir,
        layout=args.layout,
        package_layout=settings.package_layout,
    )
    print(f"exported {out_jsonl}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="main.py", description="Coding task factory")
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("preflight", help="run preflight checks and dependency setup on a repo")
    p.add_argument("--repo", default=None, help="target repository path or Git URL (overrides settings.yaml)")
    p.add_argument("--ref", default=None, help="git branch, tag, or commit SHA")
    p.add_argument("--no-install", action="store_true", help="skip venv/pip dependency installation")
    p = sub.add_parser("analyze", help="index a repo and run its baseline tests")
    p.add_argument("--repo", default=None, help="target repository path or Git URL (overrides settings.yaml)")
    p.add_argument("--ref", default=None, help="git branch, tag, or commit SHA")
    p = sub.add_parser("generate", help="generate, validate and save tasks")
    p.add_argument("--repo", default=None, help="target repository path or Git URL (overrides settings.yaml)")
    p.add_argument("--ref", default=None, help="git branch, tag, or commit SHA")
    p.add_argument("--track", choices=["A", "B", "both"], default="both")
    p.add_argument("--n", type=int, default=10)
    p.add_argument("--seed", type=int, default=42)
    p.add_argument("--no-cache", action="store_true", help="disable the LLM disk cache")
    p = sub.add_parser("validate", help="validate one saved task")
    p.add_argument("--task", required=True)
    p.add_argument("--repo", default=None, help="target repository path or Git URL (overrides settings.yaml)")
    p.add_argument("--ref", default=None, help="git branch, tag, or commit SHA")
    p = sub.add_parser("eval", help="benchmark models on the saved tasks")
    p.add_argument("--repo", default=None, help="target repository path or Git URL (overrides settings.yaml)")
    p.add_argument("--ref", default=None, help="git branch, tag, or commit SHA")
    p.add_argument("--models", default="mock-weak,mock-strong")
    p.add_argument("--no-cache", action="store_true", help="disable the LLM disk cache")
    sub.add_parser("report", help="build charts and results/report.html")
    p = sub.add_parser("run-all", help="generate -> validate -> eval -> report")
    p.add_argument("--repo", default=None, help="target repository path or Git URL (overrides settings.yaml)")
    p.add_argument("--ref", default=None, help="git branch, tag, or commit SHA")
    p.add_argument("--seed", type=int, default=42)
    p.add_argument("--n", type=int, default=0, help="tasks per track (default: generation.n_per_track in settings)")
    p.add_argument("--no-cache", action="store_true", help="disable the LLM disk cache")
    sub.add_parser("check-hardcoding", help="verify src/ has no repo-specific strings outside mock_library.py")
    p = sub.add_parser("list-models", help="list available models from an OpenAI-compatible provider")
    p.add_argument("--provider", required=True, help="provider name (groq, deepseek, nvidia)")
    p = sub.add_parser("demo", help="fast live validation demo on one saved task")
    p.add_argument("--task", default=None, help="task id in tasks/ (default: first saved task)")
    p.add_argument("--repo", default=None, help="target repository path or Git URL (overrides settings.yaml)")
    p.add_argument("--ref", default=None, help="git branch, tag, or commit SHA")
    p = sub.add_parser("export-tasks", help="export task bank to SWE-bench JSONL + folders")
    p.add_argument("--layout", choices=["swebench", "default"], default="swebench")
    p.add_argument("--out", default="exported", help="output directory")
    p.add_argument("--repo", default=None, help="target repository path or Git URL (overrides settings.yaml)")
    p.add_argument("--ref", default=None, help="git branch, tag, or commit SHA")
    return parser


COMMANDS = {
    "preflight": cmd_preflight,
    "analyze": cmd_analyze, "generate": cmd_generate,
    "validate": cmd_validate, "eval": cmd_eval,
    "report": cmd_report, "run-all": cmd_run_all,
    "check-hardcoding": cmd_check_hardcoding,
    "list-models": cmd_list_models,
    "demo": cmd_demo,
    "export-tasks": cmd_export_tasks,
}


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    settings = load_settings()
    if getattr(args, "repo", None):
        settings.repo = args.repo
    if getattr(args, "no_cache", False):
        settings.llm.cache = False
    if args.command not in ("report", "check-hardcoding", "list-models", "demo") and not settings.repo:
        print("error: no --repo specified and settings.yaml has no repo", file=sys.stderr)
        return 2
    return COMMANDS[args.command](args, settings)


if __name__ == "__main__":
    sys.exit(main())
