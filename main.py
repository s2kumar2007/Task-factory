"""coding-task-factory CLI."""
import argparse
import sys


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


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    print(f"'{args.command}' is not implemented yet")
    return 0


if __name__ == "__main__":
    sys.exit(main())
