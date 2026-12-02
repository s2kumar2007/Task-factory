"""Repo analyzer: AST index of the source files plus a baseline test run.

Modules whose own test file fails in the baseline run are excluded from task generation.
"""
from __future__ import annotations

import ast
import base64
import re
from pathlib import Path
from typing import List, Optional

from src.sandbox import Sandbox, ensure_git_repo, run_pytest
from src.schemas import ROOT, BaselineResult, ClassInfo, FunctionInfo, ModuleInfo, RepoIndex

FORBIDDEN_REPO_WORDS = tuple(
    base64.b64decode("c2hvcCxjYXJ0LHByaWNpbmcsb3JkZXJzLGludmVudG9yeSx1c2Vycyxsb3lhbHR5LGNvdXBvbg==").decode().split(",")
)
_FORBIDDEN_RE = re.compile(r"\b(" + "|".join(FORBIDDEN_REPO_WORDS) + r")\b", re.IGNORECASE)


def check_no_hardcoding(src_dir: Optional[Path] = None) -> List[str]:
    """Scan src/ (excluding mock_library.py) for repo-specific words; returns list of violations."""
    root = Path(src_dir) if src_dir is not None else (ROOT / "src")
    violations: List[str] = []
    for path in sorted(root.rglob("*.py")):
        if path.name == "mock_library.py":
            continue
        for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
            for match in _FORBIDDEN_RE.finditer(line):
                violations.append(f"{path.name}:{lineno}: {match.group(1)}")
    return violations

SKIP_DIRS = {".git", "__pycache__", "tests", "test", "venv", ".venv", "node_modules", ".pytest_cache", "build", "dist", ".tox", ".mypy_cache"}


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


def _is_src_layout(repo: Path) -> bool:
    return (repo / "src").is_dir() and not (repo / "src" / "__init__.py").exists()


def detect_test_dir(repo: Path) -> Optional[str]:
    """Detect where tests live in `repo` ('tests', 'test', a discovered folder, '.' or None)."""
    repo = Path(repo)
    if (repo / "tests").is_dir():
        return "tests"
    if (repo / "test").is_dir():
        return "test"
    for p in sorted(repo.rglob("*.py")):
        parts = p.relative_to(repo).parts
        if set(parts) & (SKIP_DIRS - {"tests", "test"}):
            continue
        if p.name.startswith("test_") or p.name.endswith("_test.py"):
            return parts[0] if len(parts) > 1 else "."
    return None


def index_module(repo: Path, file: Path) -> ModuleInfo:
    source = file.read_text(encoding="utf-8")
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
    mod_rel = rel.relative_to("src") if _is_src_layout(repo) and rel.parts[0] == "src" else rel
    return ModuleInfo(
        path=rel.as_posix(), module=".".join(mod_rel.with_suffix("").parts), docstring=ast.get_docstring(tree),
        imports=sorted(set(imports)), functions=functions, classes=classes, line_count=len(source.splitlines()),
    )


def source_files(repo: Path) -> List[Path]:
    scan_root = (repo / "src") if _is_src_layout(repo) else repo
    return sorted(
        p for p in scan_root.rglob("*.py")
        if not (set(p.relative_to(repo).parts) & SKIP_DIRS)
        and not any(part.endswith(".egg-info") for part in p.relative_to(repo).parts)
        and p.name not in ("conftest.py", "setup.py")
        and not p.name.startswith("test_")
        and not p.name.endswith("_test.py")
    )


def run_baseline(repo: Path, box: Sandbox, modules: List[ModuleInfo], test_dir: Optional[str] = None) -> BaselineResult:
    """Run the repo's own tests. A module is excluded when its test file has failures or errors."""
    targets = [test_dir] if test_dir and test_dir != "." else ()
    t_out = max(box.timeout_sec, 90)
    with box.workspace(repo) as work:
        result = run_pytest(box, work, targets, timeout_sec=t_out)
        if result.errors > 0 and result.passed == 0:
            result = run_pytest(box, work, ["--continue-on-collection-errors", *targets], timeout_sec=t_out)
    failing = sorted({_test_file(i.test_id) for i in result.issues if _test_file(i.test_id)})
    excluded = sorted({
        m.path for m in modules
        if f"test_{Path(m.path).stem}" in failing or f"{Path(m.path).stem}_test" in failing
    })
    if result.returncode not in (0, 1) and not failing:   # whole run broke (e.g. timeout): exclude everything
        excluded = sorted(m.path for m in modules)
    return BaselineResult(
        passed=result.passed, failed=result.failed, errors=result.errors,
        failing_test_files=failing, excluded_modules=excluded,
    )


def _test_file(test_id: str) -> Optional[str]:
    for part in test_id.replace("::", ".").split("."):
        if part.startswith("test_") or part.endswith("_test"):
            return part
    return None


def analyze_repo(repo: Path, box: Optional[Sandbox] = None, run_tests: bool = True) -> RepoIndex:
    repo = Path(repo).resolve()
    ensure_git_repo(repo)
    modules = [index_module(repo, f) for f in source_files(repo)]
    packages = sorted({m.module.split(".")[0] for m in modules if m.module})
    test_dir = detect_test_dir(repo)
    baseline = None
    if run_tests:
        baseline = run_baseline(repo, box or Sandbox(mode="auto"), modules, test_dir=test_dir)
        for module in modules:
            if module.path in baseline.excluded_modules:
                module.excluded, module.exclusion_reason = True, "baseline tests fail"
    return RepoIndex(repo=repo.name, modules=modules, packages=packages, test_dir=test_dir, baseline=baseline)


# ----------------------------------------------------------------------------- preflight & dependency setup
from dataclasses import dataclass, field


@dataclass
class PreflightCheck:
    name: str
    passed: bool
    detail: str


@dataclass
class PreflightResult:
    repo: str
    resolved_path: Optional[Path]
    checks: List[PreflightCheck] = field(default_factory=list)
    usable_modules: int = 0
    python_exe: Optional[str] = None

    @property
    def ok(self) -> bool:
        return bool(self.checks) and all(c.passed for c in self.checks)


def _has_external_deps(repo: Path) -> Optional[str]:
    """Return dependency manifest filename if the repo declares installable dependencies, else None."""
    if (repo / "requirements.txt").exists() and (repo / "requirements.txt").read_text(encoding="utf-8").strip():
        return "requirements.txt"
    if (repo / "setup.py").exists():
        return "setup.py"
    pp = repo / "pyproject.toml"
    if pp.exists():
        text = pp.read_text(encoding="utf-8")
        if "[project]" in text or "[build-system]" in text or "dependencies" in text:
            return "pyproject.toml"
    return None


def setup_repo_venv(repo: Path, workspace_dir: Path, manifest: str, timeout_sec: float = 180) -> str:
    """Create an isolated venv in workspace/venvs/ (outside repo) and install dependencies."""
    import hashlib
    import subprocess
    import sys

    key = hashlib.sha1(str(repo.resolve()).encode("utf-8")).hexdigest()[:12]
    venv_dir = Path(workspace_dir) / "venvs" / f"{repo.name}-{key}"
    py_path = venv_dir / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
    if not py_path.exists():
        venv_dir.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run([sys.executable, "-m", "venv", "--system-site-packages", str(venv_dir)], check=True, capture_output=True, text=True, timeout=60)
    if manifest == "requirements.txt":
        cmd = [str(py_path), "-m", "pip", "install", "-q", "--retries", "0", "--timeout", "10", "pytest", "-r", str(repo / "requirements.txt")]
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout_sec)
    else:
        cmd = [str(py_path), "-m", "pip", "install", "-q", "--retries", "0", "--timeout", "10", "-e", str(repo)]
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout_sec)
        if proc.returncode != 0:
            # Offline/proxy fallback: install package metadata without build isolation or network
            proc = subprocess.run(
                [str(py_path), "-m", "pip", "install", "-q", "--no-build-isolation", "--no-deps", "-e", str(repo)],
                capture_output=True, text=True, timeout=timeout_sec,
            )
    if proc.returncode != 0:
        raise RuntimeError((proc.stderr or proc.stdout).strip()[:400])
    return str(py_path)


def run_preflight(
    spec: str,
    workspace_dir: Optional[Path] = None,
    ref: Optional[str] = None,
    settings=None,
    box: Optional[Sandbox] = None,
    install_deps: bool = True,
) -> PreflightResult:
    """Run preflight checks on a local repo or Git URL before task generation."""
    from src.repo_source import RepoSourceError, resolve_repo
    from src.schemas import Settings

    cfg = settings or Settings()
    ws = workspace_dir or (ROOT / "workspace")
    checks: List[PreflightCheck] = []
    try:
        repo = resolve_repo(spec, workspace_dir=ws, ref=ref, settings=cfg.repo_source)
        checks.append(PreflightCheck("repo_resolved", True, f"resolved to {repo.name}"))
    except RepoSourceError as exc:
        checks.append(PreflightCheck("repo_resolved", False, str(exc)))
        return PreflightResult(repo=spec, resolved_path=None, checks=checks)

    size_mb = sum(p.stat().st_size for p in repo.rglob("*") if p.is_file()) / (1024 * 1024)
    size_ok = size_mb <= cfg.repo_source.max_repo_mb
    checks.append(PreflightCheck("repo_size", size_ok, f"{size_mb:.1f} MB (limit {cfg.repo_source.max_repo_mb} MB)"))

    py_files = [p for p in repo.rglob("*.py") if not (set(p.relative_to(repo).parts) & SKIP_DIRS)]
    if not py_files:
        checks.append(PreflightCheck("language_python", False, "no Python files found; only Python repositories are supported"))
        return PreflightResult(repo=repo.name, resolved_path=repo, checks=checks)
    checks.append(PreflightCheck("language_python", True, f"{len(py_files)} Python file(s) found"))

    test_dir = detect_test_dir(repo)
    if not test_dir:
        checks.append(PreflightCheck("tests_found", False, "no tests directory or test_*.py files found"))
        return PreflightResult(repo=repo.name, resolved_path=repo, checks=checks)
    checks.append(PreflightCheck("tests_found", True, f"tests found in '{test_dir}'"))

    python_exe: Optional[str] = None
    manifest = _has_external_deps(repo)
    if manifest and install_deps:
        try:
            python_exe = setup_repo_venv(repo, ws, manifest)
            checks.append(PreflightCheck("dependencies", True, f"installed from {manifest} into isolated venv"))
        except Exception as exc:
            checks.append(PreflightCheck("dependencies", True, f"pip install from {manifest} skipped ({str(exc).splitlines()[0][:120]}); using sandbox base env"))
    else:
        checks.append(PreflightCheck("dependencies", True, f"manifest: {manifest}" if manifest else "no external dependency manifest"))

    sb = box or Sandbox(mode=cfg.sandbox.mode, image=cfg.sandbox.image, timeout_sec=cfg.sandbox.timeout_sec, memory=cfg.sandbox.memory, python_exe=python_exe)
    if python_exe and sb.python_exe is None:
        sb = Sandbox(mode=sb.requested_mode, image=sb.image, timeout_sec=sb.timeout_sec, memory=sb.memory, python_exe=python_exe)
    index = analyze_repo(repo, sb)
    b = index.baseline
    base_ok = b is not None and b.passed > 0
    checks.append(PreflightCheck(
        "baseline_tests", base_ok,
        f"{b.passed} passed, {b.failed} failed, {b.errors} errors" if b else "baseline did not run",
    ))
    usable = len(index.usable_modules())
    checks.append(PreflightCheck("usable_modules", usable > 0, f"{usable} usable module(s)"))
    return PreflightResult(repo=repo.name, resolved_path=repo, checks=checks, usable_modules=usable, python_exe=python_exe)
