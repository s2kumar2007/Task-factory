"""coding-task-factory CLI: analyze | generate | validate | eval | report | run-all."""
import argparse
import json
import sys
from pathlib import Path

from src.analyzer import analyze_repo, check_no_hardcoding, run_preflight
from src.llm import PROVIDERS, LLMClient, LLMError, list_provider_models
from src.repo_source import RepoSourceError, resolve_repo
from src.sandbox import Sandbox
from src.validators import Validator, load_task_dir
from src.schemas import ROOT, Settings, load_settings


def make_sandbox(settings: Settings) -> Sandbox:
    s = settings.sandbox
    return Sandbox.from_settings(s)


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
    (out / "repo_index.json").write_text(index.model_dump_json(indent=2), encoding="utf-8")
    print(f"repo: {index.repo}   sandbox mode: {box.mode}")
    for m in index.modules:
        flag = f"  [EXCLUDED: {m.exclusion_reason}]" if m.excluded else ""
        n_methods = sum(len(c.methods) for c in m.classes)
        print(f"  {m.path:<22} {m.line_count:>4} lines  {len(m.functions):>2} functions  {len(m.classes)} classes / {n_methods} methods{flag}")
    b = index.baseline
    print(f"baseline tests: {b.passed} passed, {b.failed} failed, {b.errors} errors; excluded modules: {b.excluded_modules or 'none'}")
    return 0 if b.ok else 1


def cmd_preflight(args, settings: Settings) -> int:
    from src.service import run_preflight as svc_preflight

    res = svc_preflight(settings.repo, ref=getattr(args, "ref", None), settings=settings, install_deps=not getattr(args, "no_install", False))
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
    box = Sandbox.from_settings(settings.sandbox, python_exe=pre.python_exe)
    llm = make_llm(settings)
    track = getattr(args, "track", None)
    tracks = list(settings.generation.tracks) if not track else (["A", "B"] if track == "both" else [track])
    n = args.n or settings.generation.n_per_track
    print(f"generating {n} task(s) per track {tracks} with seed {args.seed} (llm: {llm.name}, sandbox: {box.mode})")
    records = run_generation(settings, llm, box, pre.resolved_path, resolve(settings.tasks_dir),
                             resolve(settings.results_dir), resolve(settings.logs_dir), tracks, n, args.seed)
    counts = funnel(records)
    print("funnel: " + " -> ".join(f"{name} {counts[name]}" for name in FUNNEL_STAGES))
    s = llm.stats
    print(f"llm stats: calls={s['calls']} cache_hits={s['cache_hits']} cache_misses={s['cache_misses']} "
          f"tokens={s['prompt_tokens']}+{s['completion_tokens']}")
    return 0


def cmd_eval(args, settings: Settings) -> int:
    from src.evaluator import evaluate

    models = [x.strip() for x in args.models.split(",") if x.strip()] if args.models else list(settings.benchmark_models)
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
    from src.service import build_report

    out = build_report(settings)
    print(f"wrote {out}")
    return 0


def cmd_run_all(args, settings: Settings) -> int:
    """Fresh bank -> generate (validate + repair + save) -> [Harbor export + nop/oracle] -> benchmark -> report."""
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
    if cmd_generate(argparse.Namespace(track=None, n=n, seed=args.seed, ref=ref), settings) != 0:
        return 1
    if settings.harbor.enabled:
        cmd_export_harbor(argparse.Namespace(out=None, validate=settings.harbor.run_validation, ref=ref), settings)
    models = getattr(args, "models", None) or ",".join(settings.benchmark_models)
    cmd_eval(argparse.Namespace(models=models, ref=ref), settings)
    cmd_report(args, settings)
    print(final_summary(resolve(settings.results_dir), resolve(settings.tasks_dir)))
    return 0


def cmd_export_harbor(args, settings: Settings) -> int:
    """Write Harbor task packages for the saved feature tasks and (optionally) run the nop/oracle matrix."""
    from src.harbor_export import HarborExportError, export_harbor, find_harbor_cli, merge_validation, validate_packages

    out = resolve(args.out or settings.harbor.out_dir)
    repo = resolve_target_repo(args, settings)
    print(f"exporting Harbor packages to {out}")
    try:
        only = [t.strip() for t in args.only.split(",") if t.strip()] if getattr(args, "only", None) else None
        packages = export_harbor(resolve(settings.tasks_dir), repo, out, settings.harbor, settings.package_layout,
                                 tracks=[t for t in settings.generation.tracks if t == "A"] or ["A"], only=only)
    except HarborExportError as exc:
        print(f"harbor export failed: {exc}", file=sys.stderr)
        return 1
    print(f"exported {len(packages)} Harbor package(s)")
    if not getattr(args, "validate", False) or not packages:
        return 0
    cli = find_harbor_cli(settings.harbor.cli, settings.harbor.runner, settings.harbor.runner_image)
    if not cli:
        print('harbor CLI not found: pip install "harbor==0.25.*" (Python 3.12+) or set harbor.cli', file=sys.stderr)
        return 1
    print(f"validation matrix with {cli}: nop -> 0.0, oracle -> 1.0")
    rows = validate_packages(packages, resolve(settings.harbor.jobs_dir), cli)
    res_file = resolve(settings.results_dir) / "harbor_validation.json"
    all_rows = merge_validation(res_file, rows, out)
    valid = sum(1 for r in all_rows if r["valid"])
    print(f"harbor validation: {valid}/{len(all_rows)} package(s) valid -> {res_file}")
    return 0 if all(r["valid"] for r in rows) else 1


def cmd_factory(args, settings: Settings) -> int:
    """Innodata Track 1 factory for the three allowed repositories (all builds/tests in Docker, real LLM).
    zod (TypeScript/vitest) and jsoncpp (C++/CMake+ctest) use src/polyglot; click (Python/pytest) uses the
    Python pipeline with config/hackathon.yaml."""
    import os

    from src.polyglot.factory import Factory, FactoryConfig, FactoryError, FallbackLLM
    from src.polyglot.profiles import PROFILES, get_profile
    from src.service import load_local_env

    load_local_env()
    if args.no_cache:
        os.environ["LLM_CACHE"] = "0"
    repos = ["click", *PROFILES] if args.repo == "all" else [r.strip() for r in args.repo.split(",") if r.strip()]
    summaries, rc = {}, 0
    for key in repos:
        if key == "click":
            os.environ["CTF_CONFIG"] = "config/hackathon.yaml"
            click_settings = load_settings()
            if args.click_mode == "regenerate":
                rc |= cmd_run_all(argparse.Namespace(seed=args.seed, n=args.n, ref=None, models=None), click_settings)
            else:   # re-export the saved click tasks and re-run the Harbor matrix
                rc |= cmd_export_harbor(argparse.Namespace(out=None, validate=True, ref=None, only=None), click_settings)
            continue
        try:
            profile = get_profile(key)
        except KeyError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        clients = [LLMClient(args.provider, args.model, cache=not args.no_cache)]
        for spec in [x.strip() for x in (args.fallback or "").split(",") if x.strip()]:
            provider, _, model = spec.partition(":")
            clients.append(LLMClient(provider, model or None, cache=not args.no_cache))
        llm = FallbackLLM(clients)
        cfg = FactoryConfig(n_tasks=args.n or 5, n_ideas=args.ideas, max_repairs=args.repairs, workers=args.workers,
                            mutants=args.mutants, seed=args.seed, harbor_validate=not args.no_harbor,
                            resume=not (args.no_cache or args.fresh))
        try:
            summaries[key] = Factory(profile, llm, cfg, resolve("output")).run()
        except (FactoryError, LLMError) as exc:
            print(f"factory failed for {key}: {exc}", file=sys.stderr)
            rc = 1
    for key, s in summaries.items():
        valid = sum(1 for r in s["harbor"] if r.get("valid"))
        print(f"{key}: {len(s['tasks'])} tasks, Harbor valid {valid}/{len(s['harbor'])}, "
              f"output/{key}/harbor_tasks, {s['wall_clock_sec'] // 60} min")
    return rc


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
    from src.report import funnel_counts, load_generation
    from src.service import run_demo

    try:
        res = run_demo(task_id=args.task, repo_spec=settings.repo, ref=getattr(args, "ref", None), settings=settings)
    except FileNotFoundError as exc:
        print(str(exc))
        return 1

    print("=" * 64)
    print(f"LIVE DEMO: {res['task_id']}  (track {res['track']})")
    print("=" * 64)
    print(f"Package files: {', '.join(res.get('files', []))}")
    print("\n--- Instruction (preview) ---")
    print(res.get("instruction_preview", ""))
    print("\n--- Patch headers ---")
    for line in res.get("patch_headers", []):
        print(f"  {line}")
    print("\n--- Test preview ---")
    print("  " + ", ".join(res.get("test_names", [])))

    print("\n--- Validation proof (base -> patch -> regression -> removed) ---")
    for step in res["steps"]:
        print(f"  {step['name'] + ':':<29} {step['label']} ({step['detail']})")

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
    print(f"Demo finished in {res['duration_sec']:.1f}s")
    return 0 if res["ok"] else 1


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


def cmd_ui(args, settings: Settings) -> int:
    import subprocess

    app_path = ROOT / "dashboard" / "app.py"
    return subprocess.call([sys.executable, "-m", "streamlit", "run", str(app_path)], cwd=ROOT)  # cwd: picks up .streamlit/config.toml


def cmd_publish_report(args, settings: Settings) -> int:
    from src.service import publish_static_report

    out = publish_static_report(settings=settings)
    print(f"published static report to {out}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="main.py", description="Coding task factory")
    parser.add_argument("--config", default=None, help="settings profile, e.g. config/hackathon.yaml (or set CTF_CONFIG)")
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
    p.add_argument("--track", choices=["A", "B", "both"], default=None, help="default: generation.tracks in the profile")
    p.add_argument("--n", type=int, default=0, help="tasks per track (default: generation.n_per_track in the profile)")
    p.add_argument("--seed", type=int, default=42)
    p.add_argument("--no-cache", action="store_true", help="disable the LLM disk cache")
    p = sub.add_parser("validate", help="validate one saved task")
    p.add_argument("--task", required=True)
    p.add_argument("--repo", default=None, help="target repository path or Git URL (overrides settings.yaml)")
    p.add_argument("--ref", default=None, help="git branch, tag, or commit SHA")
    p = sub.add_parser("eval", help="benchmark models on the saved tasks")
    p.add_argument("--repo", default=None, help="target repository path or Git URL (overrides settings.yaml)")
    p.add_argument("--ref", default=None, help="git branch, tag, or commit SHA")
    p.add_argument("--models", default=None, help="comma-separated provider:model list (default: benchmark_models in the profile)")
    p.add_argument("--no-cache", action="store_true", help="disable the LLM disk cache")
    sub.add_parser("report", help="build charts and results/report.html")
    p = sub.add_parser("run-all", help="generate -> validate -> eval -> report")
    p.add_argument("--repo", default=None, help="target repository path or Git URL (overrides settings.yaml)")
    p.add_argument("--ref", default=None, help="git branch, tag, or commit SHA")
    p.add_argument("--seed", type=int, default=42)
    p.add_argument("--n", type=int, default=0, help="tasks per track (default: generation.n_per_track in settings)")
    p.add_argument("--models", default=None, help="benchmark model specs (default: benchmark_models in the profile)")
    p.add_argument("--no-cache", action="store_true", help="disable the LLM disk cache")
    sub.add_parser("check-hardcoding", help="verify src/ has no repo-specific strings outside mock_library.py")
    p = sub.add_parser("list-models", help="list available models from an OpenAI-compatible provider")
    p.add_argument("--provider", required=True, choices=[x for x in PROVIDERS if x != "mock"], help="provider whose /models endpoint to query")
    p = sub.add_parser("demo", help="fast live validation demo on one saved task")
    p.add_argument("--task", default=None, help="task id in tasks/ (default: first saved task)")
    p.add_argument("--repo", default=None, help="target repository path or Git URL (overrides settings.yaml)")
    p.add_argument("--ref", default=None, help="git branch, tag, or commit SHA")
    p = sub.add_parser("export-tasks", help="export task bank to SWE-bench JSONL + folders")
    p.add_argument("--layout", choices=["swebench", "default"], default="swebench")
    p.add_argument("--out", default="exported", help="output directory")
    p.add_argument("--repo", default=None, help="target repository path or Git URL (overrides settings.yaml)")
    p.add_argument("--ref", default=None, help="git branch, tag, or commit SHA")
    p = sub.add_parser("export-harbor", help="export saved feature tasks as Harbor task packages")
    p.add_argument("--out", default=None, help="output directory (default: harbor.out_dir)")
    p.add_argument("--validate", action="store_true", help="also run harbor nop/oracle validation")
    p.add_argument("--only", default=None, help="comma-separated task ids to (re)export; default: every saved task")
    p.add_argument("--repo", default=None, help="target repository path or Git URL (overrides settings.yaml)")
    p.add_argument("--ref", default=None, help="git branch, tag, or commit SHA")
    p = sub.add_parser("factory", help="Track 1 factory for click / zod / jsoncpp (Docker + real LLM -> Harbor packages)")
    p.add_argument("--repo", default="all", help="all | click | zod | jsoncpp (comma-separated list allowed)")
    p.add_argument("--n", type=int, default=5, help="tasks per repository")
    p.add_argument("--ideas", type=int, default=9, help="ideas requested per ideation round")
    p.add_argument("--repairs", type=int, default=2, help="LLM repair attempts per task")
    p.add_argument("--workers", type=int, default=3, help="tasks implemented/validated in parallel")
    p.add_argument("--mutants", type=int, default=6, help="mutants per task for mutation testing")
    p.add_argument("--seed", type=int, default=42)
    p.add_argument("--provider", default="gemini")
    p.add_argument("--model", default="gemini-3.5-flash")
    p.add_argument("--fallback", default="nvidia:moonshotai/kimi-k3.1-pro,groq:openai/gpt-oss-120b,nvidia:minimaxai/minimax-m3.1-flash",
                   help="comma-separated provider:model list tried when the primary LLM fails (quota, network)")
    p.add_argument("--no-harbor", action="store_true", help="skip the harbor nop/oracle runs")
    p.add_argument("--no-cache", action="store_true", help="disable the LLM disk cache")
    p.add_argument("--fresh", action="store_true",
                   help="do not reuse tasks accepted / ideas discarded by the previous factory run")
    p.add_argument("--click-mode", choices=["validate", "regenerate"], default="validate",
                   help="click: re-validate the saved tasks with Harbor (default) or regenerate them from scratch")
    sub.add_parser("ui", help="launch the Streamlit web interface")
    sub.add_parser("publish-report", help="publish static report and task pages to docs/")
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
    "export-harbor": cmd_export_harbor,
    "factory": cmd_factory,
    "ui": cmd_ui,
    "publish-report": cmd_publish_report,
}


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    if args.config:
        import os
        os.environ["CTF_CONFIG"] = args.config  # also seen by service-layer calls and the UI subprocess
    settings = load_settings()
    if getattr(args, "repo", None):
        settings.repo = args.repo
    if getattr(args, "no_cache", False):
        settings.llm.cache = False
    if args.command not in ("report", "check-hardcoding", "list-models", "demo", "ui", "publish-report", "factory") and not settings.repo:
        print("error: no --repo specified and settings.yaml has no repo", file=sys.stderr)
        return 2
    return COMMANDS[args.command](args, settings)


if __name__ == "__main__":
    sys.exit(main())
