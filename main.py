"""coding-task-factory CLI: analyze | generate | validate | eval | report | run-all."""
import argparse
import json
import sys
from pathlib import Path

from src.analyzer import analyze_repo
from src.generator import estimate_difficulty, generate_track_a
from src.llm import LLMClient
from src.sandbox import Sandbox
from src.validators import Validator, load_task_dir
from src.schemas import ROOT, Settings, load_settings


def make_sandbox(settings: Settings) -> Sandbox:
    s = settings.sandbox
    return Sandbox(mode=s.mode, image=s.image, timeout_sec=s.timeout_sec, memory=s.memory)


def make_llm(settings: Settings) -> LLMClient:
    return LLMClient(settings.llm.provider, settings.llm.model)


def resolve(path: str) -> Path:
    p = Path(path)
    return p if p.is_absolute() else ROOT / p


def cmd_analyze(args, settings: Settings) -> int:
    box = make_sandbox(settings)
    index = analyze_repo(resolve(args.repo), box)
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


def cmd_generate(args, settings: Settings) -> int:
    box, llm = make_sandbox(settings), make_llm(settings)
    repo = resolve(settings.repo)
    index = analyze_repo(repo, box)
    if args.track in ("B", "both"):
        print("note: Track B is added in a later phase; generating Track A only")
    out = resolve(settings.results_dir) / "candidates"
    outcomes = generate_track_a(index, llm, repo, args.n, args.seed)
    for o in outcomes:
        if o.candidate is None:
            print(f"  FAILED  {o.task_id}: {o.error}")
            continue
        c = o.candidate
        d = out / c.task_id
        d.mkdir(parents=True, exist_ok=True)
        (d / "prompt.md").write_text(c.prompt_md)
        (d / "solution.patch").write_text(c.solution_patch)
        (d / "test_task.py").write_text(c.test_code)
        print(f"  {c.task_id:<38} {estimate_difficulty(c.solution_patch, c.test_code).value:<7} {', '.join(c.target_files)}")
    print(f"{sum(1 for o in outcomes if o.candidate)}/{len(outcomes)} candidates written to {out} (not yet validated)")
    return 0


def cmd_validate(args, settings: Settings) -> int:
    task_dir = resolve(args.task) if not Path(args.task).exists() else Path(args.task).resolve()
    task = load_task_dir(task_dir)
    validator = Validator(resolve(settings.repo), make_sandbox(settings))
    result = validator.run_gates(task)
    for gate in result.gates:
        print(f"  {gate.name:<7} {'PASS' if gate.passed else 'FAIL'}  ({gate.duration_sec:.1f}s)  {gate.detail.splitlines()[0]}")
    if not result.passed:
        print(f"\n{result.first_failure.detail}")
    print(f"\n{task.task_id}: {'VALID' if result.passed else 'INVALID'}")
    return 0 if result.passed else 1


def not_ready(name: str):
    def run(args, settings: Settings) -> int:
        print(f"'{name}' is not implemented yet")
        return 0
    return run


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="main.py", description="Coding task factory")
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("analyze", help="index a repo and run its baseline tests")
    p.add_argument("--repo", default="repos/sample-shop-api")
    p = sub.add_parser("generate", help="generate, validate and save tasks")
    p.add_argument("--track", choices=["A", "B", "both"], default="both")
    p.add_argument("--n", type=int, default=10)
    p.add_argument("--seed", type=int, default=42)
    p = sub.add_parser("validate", help="validate one saved task")
    p.add_argument("--task", required=True)
    p = sub.add_parser("eval", help="benchmark models on the saved tasks")
    p.add_argument("--models", default="mock-weak,mock-strong")
    sub.add_parser("report", help="build charts and results/report.html")
    p = sub.add_parser("run-all", help="generate -> validate -> eval -> report")
    p.add_argument("--seed", type=int, default=42)
    return parser


COMMANDS = {
    "analyze": cmd_analyze, "generate": cmd_generate,
    "validate": cmd_validate, "eval": not_ready("eval"),
    "report": not_ready("report"), "run-all": not_ready("run-all"),
}


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    return COMMANDS[args.command](args, load_settings())


if __name__ == "__main__":
    sys.exit(main())
