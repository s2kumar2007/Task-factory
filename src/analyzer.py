"""Repo analyzer: AST index of the source files plus a baseline test run.

Modules whose own test file fails in the baseline run are excluded from task generation.
"""
from __future__ import annotations

import ast
from pathlib import Path
from typing import List, Optional

from src.sandbox import Sandbox, ensure_git_repo, run_pytest
from src.schemas import BaselineResult, ClassInfo, FunctionInfo, ModuleInfo, RepoIndex

SKIP_DIRS = {".git", "__pycache__", "tests", "venv", ".venv", "node_modules", ".pytest_cache"}


def _function_info(node: ast.AST, prefix: str = "") -> FunctionInfo:
    assert isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    returns = f" -> {ast.unparse(node.returns)}" if node.returns else ""
    params = [a.arg for a in [*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs]]
    if node.args.vararg:
        params.append(node.args.vararg.arg)
    if node.args.kwarg:
        params.append(node.args.kwarg.arg)
    return FunctionInfo(
        name=node.name, qualname=f"{prefix}{node.name}", signature=f"({ast.unparse(node.args)}){returns}",
        params=params, docstring=ast.get_docstring(node), lineno=node.lineno, end_lineno=node.end_lineno or node.lineno,
    )


def index_module(repo: Path, file: Path) -> ModuleInfo:
    source = file.read_text()
    tree = ast.parse(source)
    imports: List[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imports += [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module:
            imports.append(node.module)
    functions, classes = [], []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            functions.append(_function_info(node))
        elif isinstance(node, ast.ClassDef):
            methods = [_function_info(n, f"{node.name}.") for n in node.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
            classes.append(ClassInfo(name=node.name, docstring=ast.get_docstring(node), lineno=node.lineno, methods=methods))
    rel = file.relative_to(repo)
    return ModuleInfo(
        path=rel.as_posix(), module=".".join(rel.with_suffix("").parts), docstring=ast.get_docstring(tree),
        imports=sorted(set(imports)), functions=functions, classes=classes, line_count=len(source.splitlines()),
    )


def source_files(repo: Path) -> List[Path]:
    return sorted(
        p for p in repo.rglob("*.py")
        if not (set(p.relative_to(repo).parts) & SKIP_DIRS) and p.name != "conftest.py" and not p.name.startswith("test_")
    )


def run_baseline(repo: Path, box: Sandbox, modules: List[ModuleInfo]) -> BaselineResult:
    """Run the repo's own tests. A module is excluded when tests/test_<module>.py has failures or errors."""
    with box.workspace(repo) as work:
        result = run_pytest(box, work)
    failing = sorted({_test_file(i.test_id) for i in result.issues if _test_file(i.test_id)})
    excluded = sorted({m.path for m in modules if f"test_{Path(m.path).stem}" in failing})
    if result.returncode not in (0, 1) and not failing:   # whole run broke (e.g. timeout): exclude everything
        excluded = sorted(m.path for m in modules)
    return BaselineResult(
        passed=result.passed, failed=result.failed, errors=result.errors,
        failing_test_files=failing, excluded_modules=excluded,
    )


def _test_file(test_id: str) -> Optional[str]:
    for part in test_id.replace("::", ".").split("."):
        if part.startswith("test_"):
            return part
    return None


def analyze_repo(repo: Path, box: Optional[Sandbox] = None, run_tests: bool = True) -> RepoIndex:
    repo = Path(repo).resolve()
    ensure_git_repo(repo)
    modules = [index_module(repo, f) for f in source_files(repo)]
    baseline = None
    if run_tests:
        baseline = run_baseline(repo, box or Sandbox(mode="auto"), modules)
        for module in modules:
            if module.path in baseline.excluded_modules:
                module.excluded, module.exclusion_reason = True, "baseline tests fail"
    return RepoIndex(repo=repo.name, modules=modules, baseline=baseline)
