"""Task generation. Track A: the LLM writes a feature/edge-case task. Track B (Phase 6): bug injection."""
from __future__ import annotations

import ast
import json
from concurrent.futures import ThreadPoolExecutor
import random
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from src.llm import LLMClient, LLMError
from src.mutator import BUG_KINDS, Mutation, apply_mutation, find_mutations
from src.sandbox import Sandbox, count_changed_lines, make_diff, patch_paths, run_pytest
from src.schemas import (
    BugInjectionBundle, BugReportBundle, Difficulty, LLMOutputError, ModuleInfo, RepoIndex, TaskBundle, validate_bundle,
)

TEST_PRELUDE = '''import pytest


def require(obj, name):
    """Assertion-style check that `obj` already defines `name`; returns it."""
    assert hasattr(obj, name), f"{getattr(obj, '__name__', type(obj).__name__)}.{name} is not implemented"
    return getattr(obj, name)


def must_run(fn, *args, **kwargs):
    """Call fn; an unexpected exception becomes a test failure instead of a harness error."""
    try:
        return fn(*args, **kwargs)
    except Exception as exc:
        pytest.fail(f"{getattr(fn, '__name__', fn)} raised {type(exc).__name__}: {exc}")


def expect_error(exc_type, fn, *args, **kwargs):
    """Assert that fn raises exc_type; any other outcome is a test failure."""
    try:
        fn(*args, **kwargs)
    except exc_type as exc:
        return exc
    except Exception as exc:
        pytest.fail(f"expected {exc_type.__name__}, got {type(exc).__name__}: {exc}")
    pytest.fail(f"DID NOT RAISE {exc_type.__name__}")


'''

CATEGORIES_A: Dict[str, str] = {
    "new-helper": "add ONE new public function or method that does not exist yet",
    "edge-case": "an existing function mishandles an edge case; specify the exact corrected behaviour",
    "validation": "add input validation that raises specific exception types for bad input",
    "behavior-change": "extend an existing function in a backward-compatible way (for example a new optional parameter)",
    "cross-module-feature": "a feature that needs coordinated edits across 2-3 related modules",
    "refactor-with-behavior": "change an existing function's behavior or signature and update its callers across modules",
}

SYSTEM_A = """You are a senior engineer who turns an existing Python repository into realistic coding tasks for evaluating AI models.
Reply with ONE valid JSON object and nothing else (properly escape all quotes and newlines; return ONLY these keys, with NO extra keys such as task_id, category, or tags):
  "prompt_md":      the task description a developer would receive (Markdown).
  "solution_edits": (preferred) a list of exact edits [{"path": "pkg/mod.py", "search": "<text copied verbatim from the file, unique in it>", "replace": "<new text>"}].
                    Use several small edits; each "search" must appear exactly once. For a NEW file use "search": "".
                    Alternatives: "solution_files" {"pkg/mod.py": "<COMPLETE new content>"} for small files you saw in full,
                    or "solution_patch", a unified git diff (`diff --git`, `---`, `+++`, `@@` hunks).
  "test_code":      pytest test functions (no imports of the harness helpers) that verify the task.
Rules:
- prompt_md must name the exact functions/classes/parameters, their signatures, return values and error behaviour, with a few concrete examples.
- Tests must FAIL on the current repo with an assertion failure and PASS after the patch. Import only modules that exist today,
  and import every module you reference (e.g. `from click import utils` before using `utils.x`).
  The harness prepends three helpers: require(obj, "name") asserts that a not-yet-implemented attribute exists and returns it;
  must_run(fn, *args, **kwargs) calls fn and turns unexpected exceptions into test failures; expect_error(ExcType, fn, *args) asserts that fn raises ExcType. Use them instead of importing or calling new names directly.
- Every new function/class/parameter/constant name used by the tests must appear in prompt_md.
- The patch must not break the repo's existing tests, and must not touch tests/. Keep every existing function: change only what the feature needs.
- Tests must run on Linux, macOS and Windows: no platform-specific skips or Windows-only APIs. Everything must be deterministic (no clocks, randomness or network).
"""


@dataclass
class Candidate:
    task_id: str
    track: str                       # "A" or "B"
    category: str
    slot: str
    target_files: List[str]
    prompt_md: str
    solution_patch: str
    test_code: str                   # final test_task.py content (prelude included)
    setup_patch: str = ""            # Track B: injects the bug into the base repo
    bug_origin: Optional[str] = None # Track B: "ast" | "llm"
    context: Dict[str, object] = field(default_factory=dict)


@dataclass
class GenerationOutcome:
    task_id: str
    track: str
    category: str
    slot: str
    candidate: Optional[Candidate]
    error: Optional[str] = None


@dataclass
class Plan:
    slot: str
    module_path: str
    category: str
    related_files: List[str] = field(default_factory=list)


def validate_llm_bundle(raw: Dict[str, Any], model_cls: type):
    """Filter LLM reply to declared schema fields and run strict schema validation."""
    if isinstance(raw, dict):
        allowed = set(model_cls.model_fields)
        cleaned = {k: v for k, v in raw.items() if k in allowed}
        if model_cls is TaskBundle:
            for key in ("solution_files", "solution_patch", "solution_edits"):
                if not cleaned.get(key) and any(cleaned.get(k) for k in ("solution_files", "solution_patch", "solution_edits")):
                    cleaned.pop(key, None)
    else:
        cleaned = raw
    return validate_bundle(cleaned, model_cls)


def _splice_buggy_function(original: str, buggy_function: str, lineno: int, end_lineno: int) -> str:
    """Replace lines [lineno..end_lineno] with `buggy_function`, preserving original indentation."""
    lines = original.splitlines()
    start_idx = max(0, lineno - 1)
    orig_first = lines[start_idx] if start_idx < len(lines) else ""
    orig_indent = orig_first[: len(orig_first) - len(orig_first.lstrip(" \t"))]
    fn_lines = buggy_function.strip("\n").splitlines()
    if orig_indent and fn_lines and not fn_lines[0].startswith((" ", "\t")):
        fn_lines = [orig_indent + ln if ln.strip() else ln for ln in fn_lines]
    new_lines = lines[:start_idx] + fn_lines + lines[end_lineno:]
    return "\n".join(new_lines) + ("\n" if original.endswith("\n") else "")


def _package_modules(repo: Path) -> Dict[str, str]:
    """Map short names (``click``, ``utils``) to importable dotted modules of the repo's top-level packages."""
    repo = Path(repo)
    out: Dict[str, str] = {}
    for root in (repo / "src", repo):
        if not root.is_dir():
            continue
        for init in sorted(root.glob("*/__init__.py")):
            pkg = init.parent
            if pkg.name.startswith((".", "_")) or pkg.name in ("tests", "test", "docs"):
                continue
            out.setdefault(pkg.name, pkg.name)
            for mod in sorted(pkg.glob("*.py")):
                if mod.stem != "__init__" and not mod.stem.startswith("_"):
                    out.setdefault(mod.stem, f"{pkg.name}.{mod.stem}")
    return out


def add_missing_imports(body: str, repo: Optional[Path]) -> str:
    """Import repo modules a test uses by name but never imports (``utils.foo`` without ``from click import utils``)."""
    if repo is None:
        return body
    try:
        tree = ast.parse(body)
    except SyntaxError:
        return body
    import builtins
    defined = set(dir(builtins)) | {"pytest", "require", "must_run", "expect_error"}
    used = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            defined |= {(a.asname or a.name).split(".")[0] for a in node.names}
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            defined.add(node.name)
        elif isinstance(node, ast.arg):
            defined.add(node.arg)
        elif isinstance(node, ast.Name):
            if isinstance(node.ctx, (ast.Store, ast.Del)):
                defined.add(node.id)
            else:
                used.add(node.id)
    import sys as _sys

    modules = _package_modules(repo)
    stdlib = {m for m in getattr(_sys, "stdlib_module_names", ()) if not m.startswith("_")}
    lines = []
    for name in sorted(used - defined):
        dotted = modules.get(name) or (name if name in stdlib else None)
        if dotted:
            pkg, _, sub = dotted.rpartition(".")
            lines.append(f"from {pkg} import {sub}" if pkg else f"import {dotted}")
    return ("\n".join(lines) + "\n\n" + body.lstrip("\n")) if lines else body


# Scripts an English task description never needs; a run of them glued to a Latin letter is an LLM glitch token
_GLITCH = re.compile(r"(?<=[A-Za-z])[֐-ࣿऀ-෿฀-࿿ᄀ-ᇿ぀-ヿ㐀-鿿가-힯]+")


def clean_prompt_md(text: str) -> str:
    """Drop glitch tokens such as 'member of<Bengali letters> the' from LLM-written instructions."""
    return _GLITCH.sub("", text)


def finalize_test_code(body: str, repo: Optional[Path] = None) -> str:
    """Prepend the shared test helpers unless the model already defined them, and add missing repo imports."""
    body = add_missing_imports(body, repo)
    return body if "def require(" in body else TEST_PRELUDE + body.lstrip("\n")


def validate_repo_relative_path(repo: Path, rel_path: str) -> str:
    """Ensure `rel_path` stays inside `repo` and does not touch tests/."""
    norm = rel_path.replace("\\", "/").strip()
    if not norm or norm.startswith("/") or Path(norm).is_absolute() or ":" in norm.split("/")[0]:
        raise LLMOutputError(f"forbidden path outside repo: {rel_path}")
    parts = Path(norm).parts
    if ".." in parts:
        raise LLMOutputError(f"forbidden path traversal: {rel_path}")
    repo_root = Path(repo).resolve()
    target = (repo_root / norm).resolve()
    if not target.is_relative_to(repo_root) or target == repo_root:
        raise LLMOutputError(f"forbidden path outside repo: {rel_path}")
    if parts[0] in ("tests", "test") or Path(norm).name in ("test_task.py", "conftest.py", "pytest.ini"):
        raise LLMOutputError(f"forbidden path in tests/: {rel_path}")
    return norm


def _looks_truncated_override(old_content: Optional[str], new_content: str) -> bool:
    """Detect when an LLM wrote back a truncated snippet or numbered lines as a full file."""
    if "lines truncated" in new_content or "[truncated]" in new_content:
        return True
    if old_content is not None and len(old_content.splitlines()) > 300:
        if len(new_content.splitlines()) < int(len(old_content.splitlines()) * 0.6):
            return True
    return False


def files_to_patch(repo: Path, files: Dict[str, str]) -> str:
    """Build a unified diff from {rel_path: new_content} using make_diff."""
    repo = Path(repo).resolve()
    diffs: List[str] = []
    for raw_path, new_content in files.items():
        norm = validate_repo_relative_path(repo, raw_path)
        target = repo / norm
        old_content = target.read_text(encoding="utf-8") if target.exists() else None
        if _looks_truncated_override(old_content, new_content):
            raise LLMOutputError(f"solution_files for large file '{norm}' looks truncated; use solution_patch")
        diff = make_diff(norm, old_content, new_content)
        if diff:
            diffs.append(diff)
    patch = "".join(diffs)
    if not patch.strip():
        raise LLMOutputError("solution_files produced an empty patch")
    return patch


_LINE_NO = re.compile(r"^\s*\d+: ?")


def _closest_region(current: str, search: str, context: int = 6) -> str:
    """The part of the file that looks most like `search`, to show the model what the text really is."""
    import difflib

    first = next((ln.strip() for ln in search.splitlines() if ln.strip()), "")
    lines = current.splitlines()
    if not first or not lines:
        return ""
    scores = [difflib.SequenceMatcher(None, first, ln.strip()).ratio() for ln in lines]
    best = max(range(len(lines)), key=scores.__getitem__)
    if scores[best] < 0.5:
        return " No similar text exists in that file (it may not contain what you expected)."
    lo, hi = max(0, best - 2), min(len(lines), best + context)
    return " The closest text in the file is:\n```python\n" + "\n".join(lines[lo:hi]) + "\n```"


def _fuzzy_line_replace(current: str, search: str, replace: str) -> Optional[str]:
    """Match `search` line by line ignoring indentation/trailing spaces and copied "123: " line numbers.
    Returns the new content if exactly one window matches, else None."""
    def norm(lines: List[str]) -> List[str]:
        return [ln.strip() for ln in lines]

    s_lines = [_LINE_NO.sub("", ln, count=1) for ln in search.strip("\n").split("\n")]
    if all(_LINE_NO.match(ln) for ln in search.strip("\n").split("\n") if ln.strip()):
        replace = "\n".join(_LINE_NO.sub("", ln, count=1) for ln in replace.split("\n"))
    key = norm(s_lines)
    while key and not key[0]:
        key, s_lines = key[1:], s_lines[1:]
    while key and not key[-1]:
        key, s_lines = key[:-1], s_lines[:-1]
    if not key:
        return None
    lines = current.split("\n")
    stripped = norm(lines)
    hits = [i for i in range(len(lines) - len(key) + 1) if stripped[i:i + len(key)] == key]
    if len(hits) != 1:
        return None
    i = hits[0]
    # re-indent the replacement by the difference between the file's and the model's indentation of the first line
    file_ind = len(lines[i]) - len(lines[i].lstrip())
    model_ind = len(s_lines[0]) - len(s_lines[0].lstrip())
    rep_lines = replace.strip("\n").split("\n") if replace.strip() else []
    if file_ind != model_ind:
        delta = file_ind - model_ind
        rep_lines = [(" " * delta + ln) if delta > 0 and ln.strip() else (ln[min(-delta, len(ln) - len(ln.lstrip())):] if delta < 0 else ln)
                     for ln in rep_lines]
    return "\n".join(lines[:i] + rep_lines + lines[i + len(key):])


def edits_to_patch(repo: Path, edits: List[Dict[str, str]]) -> str:
    """Build a unified diff from exact search/replace edits (robust for large files the LLM only saw in part)."""
    repo = Path(repo).resolve()
    new_files: Dict[str, Optional[str]] = {}
    old_files: Dict[str, Optional[str]] = {}
    for i, edit in enumerate(edits):
        if not isinstance(edit, dict) or "path" not in edit or "replace" not in edit:
            raise LLMOutputError(f"solution_edits[{i}] needs 'path', 'search' and 'replace'")
        norm = validate_repo_relative_path(repo, str(edit["path"]))
        if norm not in new_files:
            target = repo / norm
            old_files[norm] = target.read_text(encoding="utf-8") if target.exists() else None
            new_files[norm] = old_files[norm]
        current = new_files[norm]
        search = str(edit.get("search") or "")
        replace = str(edit["replace"])
        if current is None or not search:
            if current is not None and current.strip():
                raise LLMOutputError(f"solution_edits[{i}]: empty 'search' is only allowed for a new file ({norm} exists)")
            new_files[norm] = replace
            continue
        count = current.count(search)
        if count == 0:
            stripped = search.strip("\n")
            count = current.count(stripped) if stripped else 0
            if count == 1:
                search = stripped
                replace = replace.strip("\n")
        if count == 1:
            new_files[norm] = current.replace(search, replace, 1)
            continue
        fuzzy = _fuzzy_line_replace(current, search, replace)
        if fuzzy is None:
            raise LLMOutputError(
                f"solution_edits[{i}]: 'search' text must occur exactly once in {norm} (found {count}); copy it verbatim "
                f"from the file.{_closest_region(current, search)}")
        new_files[norm] = fuzzy
    patch = "".join(make_diff(path, old_files[path], content or "") for path, content in new_files.items())
    if not patch.strip():
        raise LLMOutputError("solution_edits produced an empty patch")
    return patch


def _sanitize_llm_diff(patch: str) -> str:
    """Fix the usual LLM diff slips: code fences, CRLF, and blank context lines that lost their leading space."""
    lines = patch.replace("\r\n", "\n").split("\n")
    out: List[str] = []
    in_hunk = False
    for line in lines:
        if line.startswith("```"):
            continue
        if line.startswith("@@"):
            in_hunk = True
        elif line.startswith(("diff --git", "--- ", "+++ ", "index ", "new file", "deleted file")):
            in_hunk = False
        elif in_hunk and line == "":
            line = " "
        out.append(line)
    while out and out[-1] in ("", " "):
        out.pop()
    return "\n".join(out) + "\n"


def normalize_patch(repo: Path, patch: str) -> str:
    """Apply an LLM-written diff leniently (recounted hunks, fuzzy whitespace) to a scratch copy of the touched
    files and return a clean diff regenerated from the result. Returns the input unchanged if it cannot be applied."""
    import shutil
    import subprocess
    import tempfile

    repo = Path(repo).resolve()
    fixed = _sanitize_llm_diff(patch)
    paths = patch_paths(fixed)
    tmp = Path(tempfile.mkdtemp(prefix="ctf-norm-"))
    try:
        for rel in paths:
            src = repo / rel
            if src.is_file():
                (tmp / rel).parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(src, tmp / rel)
        (tmp / "fix.patch").write_text(fixed, encoding="utf-8", newline="\n")
        for extra in ([], ["--ignore-whitespace"], ["--ignore-whitespace", "--unidiff-zero"], ["--ignore-whitespace", "--unidiff-zero", "-C1"]):
            proc = subprocess.run(["git", "apply", "--recount", "--whitespace=nowarn", *extra, "fix.patch"],
                                  cwd=tmp, capture_output=True, text=True, timeout=30)
            if proc.returncode == 0:
                break
        else:
            return patch
        out = []
        for rel in paths:
            old = (repo / rel).read_text(encoding="utf-8") if (repo / rel).is_file() else None
            new = (tmp / rel).read_text(encoding="utf-8") if (tmp / rel).is_file() else ""
            out.append(make_diff(rel, old, new))
        clean = "".join(out)
        return clean if clean.strip() else patch
    except (OSError, UnicodeDecodeError, subprocess.SubprocessError):
        return patch
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def check_not_destructive(repo: Path, patch: str, max_removed_share: float = 0.5, min_lines: int = 60) -> str:
    """Reject reference patches that delete most of an existing file (a truncated rewrite, not a feature)."""
    removed: Dict[str, int] = {}
    current = None
    for line in patch.splitlines():
        if line.startswith("--- "):
            current = line[4:].strip()
            current = current[2:] if current.startswith("a/") else current
        elif line.startswith("-") and not line.startswith("---") and current and current != "/dev/null":
            removed[current] = removed.get(current, 0) + 1
    for rel, count in removed.items():
        target = Path(repo) / rel
        if not target.is_file():
            continue
        total = len(target.read_text(encoding="utf-8", errors="replace").splitlines())
        if total >= min_lines and count > max_removed_share * total:
            raise LLMOutputError(
                f"the solution deletes {count} of {total} lines of {rel}; change only what the feature needs "
                "(use small solution_edits) and keep the rest of the file")
    return patch


def resolve_solution_patch(repo: Path, bundle: TaskBundle) -> str:
    """Return a unified diff from solution_files, solution_edits or solution_patch (first one that works),
    after checking it does not wipe out most of an existing file."""
    return check_not_destructive(repo, _resolve_solution_patch(repo, bundle))


def _resolve_solution_patch(repo: Path, bundle: TaskBundle) -> str:
    errors: List[str] = []
    if bundle.solution_files is not None:
        try:
            return files_to_patch(repo, bundle.solution_files)
        except LLMOutputError as exc:
            errors.append(str(exc))
    if bundle.solution_edits:
        try:
            return edits_to_patch(repo, bundle.solution_edits)
        except LLMOutputError as exc:
            errors.append(str(exc))
    if bundle.solution_patch is None:
        raise LLMOutputError("; ".join(errors) or "no solution provided")
    paths = patch_paths(bundle.solution_patch)
    if not paths:
        raise LLMOutputError("solution_patch touches no files")
    for p in paths:
        validate_repo_relative_path(repo, p)
    return normalize_patch(repo, bundle.solution_patch)


def make_task_id(track: str, slot: str, seed: int) -> str:
    return f"{track.lower()}-{slot.replace(':', '-').replace('_', '-')}-s{seed}"


def _infer_packages(paths: Sequence[str]) -> set:
    pkgs = set()
    for p in paths:
        parts = Path(p).parts
        if len(parts) >= 2 and parts[0] == "src":
            pkgs.add(parts[1])
        elif len(parts) >= 2:
            pkgs.add(parts[0])
        elif parts:
            pkgs.add(Path(parts[0]).stem)
    return pkgs


def estimate_difficulty(solution_patch: str, test_code: str, packages: Optional[Sequence[str]] = None) -> Difficulty:
    """Heuristic: size of the reference change, number of files, and number of repo modules the tests touch."""
    changed = count_changed_lines(solution_patch)
    touched = patch_paths(solution_patch)
    files = len(touched)
    pkg_set = set(packages) if packages else _infer_packages(touched)
    modules = set()
    try:
        for node in ast.walk(ast.parse(test_code)):
            if isinstance(node, ast.ImportFrom) and node.module:
                if node.module in pkg_set:
                    modules.update(a.name for a in node.names)
                else:
                    top = node.module.split(".")[0]
                    if top in pkg_set and "." in node.module:
                        modules.add(node.module.split(".")[1])
            elif isinstance(node, ast.Import):
                for a in node.names:
                    top = a.name.split(".")[0]
                    if top in pkg_set and "." in a.name:
                        modules.add(a.name.split(".")[1])
    except SyntaxError:
        pass
    score = changed + 6 * max(files - 1, 0) + 4 * max(len(modules) - 1, 0)
    return Difficulty.easy if score <= 6 else Difficulty.medium if score <= 16 else Difficulty.hard


# ------------------------------------------------------------------------------ Track A
def resolve_related_modules(index: RepoIndex, module_path: str, limit: int = 3) -> List[ModuleInfo]:
    """Return RepoIndex modules imported by or importing `module_path` (excluding itself)."""
    target = next((m for m in index.modules if m.path == module_path), None)
    if target is None:
        return []
    imported = resolve_imported_modules(index, module_path)
    seen = {module_path} | {m.path for m in imported}
    importers: List[ModuleInfo] = []
    for mod in index.modules:
        if mod.path in seen or Path(mod.path).stem == "__init__":
            continue
        if target.module in mod.imports or any(imp.startswith(f"{target.module}.") for imp in mod.imports):
            seen.add(mod.path)
            importers.append(mod)
    return (imported + importers)[:limit]


_PLATFORM_ONLY = re.compile(r"^\s*assert sys\.platform\s*[!=]=|^\s*if sys\.platform\s*!=\s*['\"]win32['\"]:\s*raise", re.M)


def is_platform_specific(source: str) -> bool:
    """Modules that refuse to import on other platforms (e.g. click._winconsole) cannot give portable tasks."""
    return bool(_PLATFORM_ONLY.search(source))


def plan_track_a(index: RepoIndex, llm: LLMClient, n: int, seed: int, exclude_slots: Sequence[str] = (),
                 prefer_new_modules: Sequence[str] = (), repo: Optional[Path] = None) -> List[Plan]:
    """Pick n distinct (module, category) slots, seeded. Excluded modules and already-used slots are never planned."""
    supported = llm.supported_slots("A")
    plans = []
    for module in index.usable_modules():
        stem = Path(module.path).stem
        if stem == "__init__":
            continue
        if repo is not None:
            try:
                if is_platform_specific((Path(repo) / module.path).read_text(encoding="utf-8")):
                    continue
            except OSError:
                pass
        related = [m.path for m in resolve_related_modules(index, module.path)]
        for category in CATEGORIES_A:
            slot = f"{stem}:{category}"
            if supported is None or slot in supported:
                rel = related if category in ("cross-module-feature", "refactor-with-behavior") else []
                plans.append(Plan(slot, module.path, category, rel))
    plans.sort(key=lambda p: p.slot)
    random.Random(f"A-{seed}").shuffle(plans)
    skip = set(exclude_slots)
    plans = [p for p in plans if p.slot not in skip]
    if prefer_new_modules:   # top-up: modules without a task first (stable order), for more diverse task sets
        covered = set(prefer_new_modules)
        plans.sort(key=lambda p: p.slot.split(":")[0] in covered)
    return plans[:n]


def resolve_imported_modules(index: RepoIndex, module_path: str) -> List[ModuleInfo]:
    """Return RepoIndex modules directly imported by `module_path` (excluding itself)."""
    target = next((m for m in index.modules if m.path == module_path), None)
    if target is None:
        return []
    by_dotted = {m.module: m for m in index.modules}
    resolved: List[ModuleInfo] = []
    seen = {module_path}
    for imp in target.imports:
        mod = by_dotted.get(imp)
        if mod is not None and mod.path not in seen:
            seen.add(mod.path)
            resolved.append(mod)
    return resolved


def related_test_names(repo: Path, index: RepoIndex, module_path: str, limit: int = 15) -> List[str]:
    """Return names of existing tests related to `module_path` (names only)."""
    stem = Path(module_path).stem
    test_root = repo / index.test_dir if index.test_dir and index.test_dir != "." else repo
    if not test_root.exists():
        return []
    candidates = [
        p for p in sorted(test_root.rglob("*.py"))
        if p.stem in (f"test_{stem}", f"{stem}_test")
    ]
    names: List[str] = []
    for path in candidates:
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except (OSError, SyntaxError):
            continue
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test_"):
                names.append(node.name)
            elif isinstance(node, ast.ClassDef):
                for item in node.body:
                    if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)) and item.name.startswith("test_"):
                        names.append(f"{node.name}.{item.name}")
            if len(names) >= limit:
                return names[:limit]
    return names[:limit]


def build_prompt_a(
    index: RepoIndex, plan: Plan, repo: Path, avoid: List[str], max_prompt_chars: int = 24000,
) -> str:
    source = (repo / plan.module_path).read_text(encoding="utf-8")
    imported = resolve_imported_modules(index, plan.module_path)
    extra_related = [
        m for m in resolve_related_modules(index, plan.module_path)
        if m.path not in {im.path for im in imported}
    ] if plan.category in ("cross-module-feature", "refactor-with-behavior") else []
    context_mods = imported + extra_related
    test_names = related_test_names(repo, index, plan.module_path)

    source_lines = source.splitlines()
    if len(source) > int(max_prompt_chars * 0.6) and len(source_lines) > 300:
        keep = max(300, min(len(source_lines), int(max_prompt_chars * 0.6) // max(1, len(source) // len(source_lines))))
        shown = "\n".join(source_lines[:keep])
        target_block = (
            f"Target file `{plan.module_path}` ({len(source_lines)} lines, showing the first {keep} exactly; "
            f"the remaining {len(source_lines) - keep} lines are omitted). Change only code you can see, "
            f"using `solution_edits` (NOT `solution_files`, which needs the whole file):\n"
            f"```python\n{shown}\n# ... [{len(source_lines) - keep} more lines omitted]\n```\n\n"
        )
    else:
        target_block = (f"Target file `{plan.module_path}` (exact current content; copy `search` text from here verbatim):\n"
                        f"```python\n{source}```\n\n")
    tests_block = f"Related existing tests for `{plan.module_path}` (names only): {', '.join(test_names) or 'none'}\n\n"
    allowed_files = [plan.module_path, *[p for p in plan.related_files if p != plan.module_path]]
    files_line = (
        f"Files you may change (multi-file `solution_files` encouraged): {', '.join(allowed_files)}.\n"
        if len(allowed_files) > 1
        else f"Primary file to change: {plan.module_path}.\n"
    )
    footer = (
        f"Task category: {plan.category}: {CATEGORIES_A[plan.category]}.\n"
        f"{files_line}"
        f"Other tasks already planned (do not duplicate them): {', '.join(avoid) or 'none'}.\n"
        "Return the JSON object now."
    )

    overview_block = f"Repository overview (signatures):\n{index.summary()}\n\n"
    imported_blocks = "".join(
        f"Directly imported module `{m.path}`:\n```python\n{(repo / m.path).read_text(encoding='utf-8')}```\n\n"
        for m in context_mods
    )
    extra = overview_block + imported_blocks
    full = extra + target_block + tests_block + footer
    if len(full) <= max_prompt_chars:
        return full

    marker = "\n... [truncated]\n\n"
    budget = max(0, max_prompt_chars - len(target_block) - len(tests_block) - len(footer) - len(marker))
    trimmed_extra = (extra[:budget] + marker) if budget > 0 else marker
    return trimmed_extra + target_block + tests_block + footer


def _is_fatal_api_error(error: Optional[str]) -> bool:
    """Return True for config/auth/endpoint errors that will fail every subsequent task."""
    return bool(error and any(code in error for code in ("HTTP 401", "HTTP 403", "HTTP 404", "HTTP 410", "missing API key")))


def generate_track_a(
    index: RepoIndex, llm: LLMClient, repo: Path, n: int, seed: int, max_prompt_chars: int = 24000,
    exclude_slots: Sequence[str] = (),
    prefer_new_modules: Sequence[str] = (),
) -> List[GenerationOutcome]:
    repo = Path(repo).resolve()
    plans = plan_track_a(index, llm, n, seed, exclude_slots, prefer_new_modules, repo=repo)
    if not plans:
        return []

    def _run_one(plan: Plan) -> GenerationOutcome:
        task_id = make_task_id("A", plan.slot, seed)
        context = {"track": "A", "slot": plan.slot, "repo": str(repo), "seed": seed, "task_id": task_id}
        try:
            prompt = build_prompt_a(index, plan, repo, [p.slot for p in plans if p is not plan], max_prompt_chars=max_prompt_chars)
            raw = llm.complete_json("generate_a", SYSTEM_A, prompt, context)
            try:
                bundle: TaskBundle = validate_llm_bundle(raw, TaskBundle)
                solution_patch = resolve_solution_patch(repo, bundle)
            except LLMOutputError as exc:
                if llm.provider.name == "mock":
                    raise
                # one immediate correction round-trip: the reply was well-formed JSON but could not be turned into a patch
                fix = (f"{prompt}\n\nYour previous reply could not be used:\n{str(exc)[:3000]}\n\n"
                       f"Previous reply:\n{json.dumps(raw)[:12000]}\n\nReturn the complete corrected JSON object.")
                raw = llm.complete_json("generate_a_fix", SYSTEM_A, fix, {**context, "attempt": "fix"})
                bundle = validate_llm_bundle(raw, TaskBundle)
                solution_patch = resolve_solution_patch(repo, bundle)
        except (LLMOutputError, LLMError) as exc:
            return GenerationOutcome(task_id, "A", plan.category, plan.slot, None, str(exc))
        candidate = Candidate(
            task_id=task_id, track="A", category=plan.category, slot=plan.slot,
            target_files=patch_paths(solution_patch), prompt_md=clean_prompt_md(bundle.prompt_md),
            solution_patch=solution_patch, test_code=finalize_test_code(bundle.test_code, repo), context=context,
        )
        return GenerationOutcome(task_id, "A", plan.category, plan.slot, candidate)

    if len(plans) > 1 and llm.provider.name != "mock":
        first = _run_one(plans[0])
        if first.candidate is None and _is_fatal_api_error(first.error):
            raise LLMError(first.error)
        with ThreadPoolExecutor(max_workers=min(4, len(plans) - 1)) as pool:
            return [first, *list(pool.map(_run_one, plans[1:]))]
    return [_run_one(p) for p in plans]


# ------------------------------------------------------------------------------ Track B
SYSTEM_B = """You write realistic bug reports and regression tests for a Python repository into which a bug has been injected.
Reply with ONE valid JSON object and nothing else (properly escape all quotes and newlines; NO extra keys such as task_id, category, tags, or prompt_hash), with ONLY these exact string keys:
  "prompt_md": a bug report written by a user or QA engineer (Markdown): what happens, what was expected, concrete examples.
               Describe SYMPTOMS only. Do not name the file, line or cause of the bug and do not suggest the fix.
  "test_code": pytest test functions that FAIL on the buggy code with an assertion failure and PASS on the original code.
Use only the repo's existing public API. The harness prepends helpers: require(obj, "name"), must_run(fn, *args, **kwargs)
(turns unexpected exceptions into test failures) and expect_error(ExcType, fn, *args) (asserts fn raises ExcType).
Call the code under test through must_run / expect_error so that a wrong result or a wrong exception is an assertion-style failure.
Tests must be deterministic and cover the boundary values around the bug.
"""


@dataclass
class BPlan:
    slot: str            # "<module>:<function>:<kind>"
    mutation: Mutation


def plan_track_b(index: RepoIndex, llm: LLMClient, repo: Path, n: int, seed: int) -> List[BPlan]:
    """One injected bug per (file, kind) group, chosen with a seeded RNG, in functions the provider can handle."""
    supported = llm.supported_slots("B")
    groups: Dict[tuple, List[Mutation]] = {}
    for module in index.usable_modules():
        stem = Path(module.path).stem
        for m in find_mutations((Path(repo) / module.path).read_text(encoding="utf-8"), module.path, BUG_KINDS):
            if m.function != "<module>" and (supported is None or f"{stem}:{m.function}" in supported):
                groups.setdefault((module.path, m.kind), []).append(m)
    rng = random.Random(f"B-{seed}")
    keys = sorted(groups)
    rng.shuffle(keys)
    plans = []
    for key in keys[:n]:
        m = rng.choice(groups[key])
        plans.append(BPlan(f"{Path(m.path).stem}:{m.function}:{m.kind}", m))
    return plans


SYSTEM_BUG_INJECT = """You inject ONE realistic logic bug into a single Python function for a bug-fixing benchmark.
Reply with ONE valid JSON object and nothing else (NO extra keys; properly escape quotes and newlines; the buggy code MUST differ from the original):
  "buggy_function":  (preferred for large files) the COMPLETE modified target function definition (preserving exact indentation), OR
  "buggy_source":    the COMPLETE new content of the Python file with ONE subtle logic bug in the target function.
  "bug_description": a short internal note describing what was changed (for logging only).
Bug types: wrong condition, missing edge case, wrong ordering, wrong default, off-by-one in slicing, or wrong exception type.
Rules:
- Modify ONLY the named target function; leave every other function, class, and top-level statement unchanged.
- The returned function MUST actually change behavior compared to the original (do not return the unchanged original function).
- The code must remain syntactically valid and importable.
"""


def _extract_func_asts(source: str) -> "tuple[Dict[str, str], List[str]]":
    tree = ast.parse(source)
    funcs: Dict[str, str] = {}
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            funcs[node.name] = ast.dump(node)
        elif isinstance(node, ast.ClassDef):
            for item in node.body:
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    funcs[f"{node.name}.{item.name}"] = ast.dump(item)
    non_func = [
        ast.dump(n) for n in tree.body
        if not isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
    ]
    return funcs, non_func


def validate_llm_bug_injection(
    original: str,
    buggy_source: str,
    target_function: str,
    module_dotted: str,
    repo: Path,
    setup_patch: str,
    box: Optional[Sandbox] = None,
) -> None:
    """Reject LLM bug injection unless it parses, changes only one function, and imports cleanly."""
    try:
        orig_funcs, orig_other = _extract_func_asts(original)
        new_funcs, new_other = _extract_func_asts(buggy_source)
    except SyntaxError as exc:
        raise LLMOutputError(f"buggy_source has syntax error: {exc}") from exc
    if orig_other != new_other or set(orig_funcs) != set(new_funcs):
        raise LLMOutputError("buggy_source must not add, remove, or alter module-level statements or signatures outside the target function")
    changed = [name for name in orig_funcs if orig_funcs[name] != new_funcs[name]]
    if len(changed) != 1 or changed[0] != target_function:
        raise LLMOutputError(f"buggy_source must modify exactly '{target_function}'; changed={changed}")
    if box is not None and setup_patch.strip():
        with box.workspace(repo, setup_patch) as work:
            res = box.run_in_container(work, ["python", "-c", f"import {module_dotted}"])
            if not res.ok:
                raise LLMOutputError(f"buggy_source failed import check: {res.stderr.strip()}")


def _plan_track_b_llm(index: RepoIndex, repo: Path, n: int, seed: int) -> List[tuple]:
    candidates = []
    for mod in index.usable_modules():
        if Path(mod.path).stem == "__init__":
            continue
        for fn in mod.functions:
            candidates.append((mod, fn.qualname, fn.lineno, fn.end_lineno))
        for cls in mod.classes:
            for m in cls.methods:
                candidates.append((mod, m.qualname, m.lineno, m.end_lineno))
    candidates.sort(key=lambda item: (item[0].path, item[1]))
    random.Random(f"B-llm-{seed}").shuffle(candidates)
    return candidates[:n]


def build_prompt_b_diff(path: str, kind: str, original: str, buggy_diff: str) -> str:
    lines = original.splitlines()
    if len(lines) > 250:
        snippet = "\n".join(lines[:250]) + f"\n... [{len(lines) - 250} more lines truncated]"
    else:
        snippet = original
    return (
        f"File `{path}` (original, correct content):\n```python\n{snippet}```\n\n"
        f"The injected bug ({kind}) as a diff:\n```diff\n{buggy_diff}```\n"
        "Write the bug report and the test now."
    )


def build_prompt_b(plan: BPlan, original: str, buggy_diff: str) -> str:
    return build_prompt_b_diff(plan.mutation.path, plan.mutation.kind, original, buggy_diff)


def generate_track_b(
    index: RepoIndex,
    llm: LLMClient,
    repo: Path,
    n: int,
    seed: int,
    mode: str = "mixed",
    box: Optional[Sandbox] = None,
) -> List[GenerationOutcome]:
    repo = Path(repo).resolve()
    effective_mode = mode
    if llm.provider.name == "mock" and mode != "ast":
        if mode == "llm":
            print("[track-b] mock provider only supports AST bug injection; falling back to ast mode")
        effective_mode = "ast"

    n_ast = n if effective_mode == "ast" else (0 if effective_mode == "llm" else (n + 1) // 2)
    n_llm = n - n_ast
    outcomes: List[GenerationOutcome] = []

    if n_ast > 0:
        ast_plans = plan_track_b(index, llm, repo, n_ast, seed)

        def _run_b_ast(plan: BPlan) -> GenerationOutcome:
            m = plan.mutation
            task_id = make_task_id("B", plan.slot.replace(":", "-").replace(".", "-").lower(), seed)
            original = (repo / m.path).read_text(encoding="utf-8")
            buggy = apply_mutation(original, m)
            setup_patch, solution_patch = make_diff(m.path, original, buggy), make_diff(m.path, buggy, original)
            context = {
                "track": "B", "slot": plan.slot, "function_key": f"{Path(m.path).stem}:{m.function}", "repo": str(repo),
                "seed": seed, "task_id": task_id, "bug_origin": "ast",
                "mutation": {"kind": m.kind, "path": m.path, "function": m.function, "original": m.original, "replacement": m.replacement},
            }
            try:
                raw = llm.complete_json("generate_b", SYSTEM_B, build_prompt_b(plan, original, setup_patch), context)
                bundle = validate_llm_bundle(raw, BugReportBundle)
            except (LLMOutputError, LLMError) as exc:
                return GenerationOutcome(task_id, "B", f"bugfix:{m.kind}", plan.slot, None, str(exc))
            candidate = Candidate(
                task_id=task_id, track="B", category=f"bugfix:{m.kind}", slot=plan.slot, target_files=[m.path],
                prompt_md=clean_prompt_md(bundle.prompt_md), solution_patch=solution_patch, test_code=finalize_test_code(bundle.test_code, repo),
                setup_patch=setup_patch, bug_origin="ast", context=context,
            )
            return GenerationOutcome(task_id, "B", candidate.category, plan.slot, candidate)

        if len(ast_plans) > 1 and llm.provider.name != "mock":
            with ThreadPoolExecutor(max_workers=min(4, len(ast_plans))) as pool:
                outcomes.extend(pool.map(_run_b_ast, ast_plans))
        else:
            outcomes.extend(_run_b_ast(p) for p in ast_plans)

    if n_llm > 0:
        llm_plans = _plan_track_b_llm(index, repo, n_llm, seed)

        def _run_b_llm(item):
            mod, qualname, lineno, end_lineno = item
            slot = f"{Path(mod.path).stem}:{qualname}:llm"
            task_id = make_task_id("B", slot.replace(":", "-").replace(".", "-").lower(), seed)
            original = (repo / mod.path).read_text(encoding="utf-8")
            lines = original.splitlines()
            fn_snippet = "\n".join(lines[max(0, lineno - 1):end_lineno])
            if len(lines) > 200:
                inject_prompt = (
                    f"Target function `{qualname}` in `{mod.path}`:\n```python\n{fn_snippet}\n```\n\n"
                    f"Module `{mod.path}` signatures:\n{index.summary()}\n\n"
                    'Return JSON with "buggy_function" (only the modified target function preserving indentation) and "bug_description".'
                )
            else:
                inject_prompt = (
                    f"Module `{mod.path}` signatures:\n{index.summary()}\n\n"
                    f"Target function `{qualname}`:\n```python\n{fn_snippet}\n```\n\n"
                    f"Full file `{mod.path}`:\n```python\n{original}```\n\n"
                    "Inject ONE subtle logic bug into the target function."
                )
            context = {
                "track": "B", "slot": slot, "function_key": f"{Path(mod.path).stem}:{qualname}",
                "repo": str(repo), "seed": seed, "task_id": task_id, "bug_origin": "llm",
            }
            try:
                raw_inj = llm.complete_json("inject_bug", SYSTEM_BUG_INJECT, inject_prompt, context)
                inj = validate_llm_bundle(raw_inj, BugInjectionBundle)
                if inj.buggy_source:
                    buggy_src = inj.buggy_source
                else:
                    buggy_src = _splice_buggy_function(original, inj.buggy_function or "", lineno, end_lineno)
                setup_patch = make_diff(mod.path, original, buggy_src)
                if not setup_patch.strip():
                    raise LLMOutputError("buggy_source made no changes")
                validate_llm_bug_injection(original, buggy_src, qualname, mod.module, repo, setup_patch, box=box)
                solution_patch = make_diff(mod.path, buggy_src, original)
                raw = llm.complete_json("generate_b", SYSTEM_B, build_prompt_b_diff(mod.path, "logic-bug", original, setup_patch), context)
                bundle = validate_llm_bundle(raw, BugReportBundle)
            except (LLMOutputError, LLMError) as exc:
                return GenerationOutcome(task_id, "B", "bugfix:llm", slot, None, str(exc))
            candidate = Candidate(
                task_id=task_id, track="B", category="bugfix:llm", slot=slot, target_files=[mod.path],
                prompt_md=clean_prompt_md(bundle.prompt_md), solution_patch=solution_patch, test_code=finalize_test_code(bundle.test_code, repo),
                setup_patch=setup_patch, bug_origin="llm", context=context,
            )
            return GenerationOutcome(task_id, "B", candidate.category, slot, candidate)

        if len(llm_plans) > 1 and llm.provider.name != "mock":
            with ThreadPoolExecutor(max_workers=min(4, len(llm_plans))) as pool:
                outcomes.extend(pool.map(_run_b_llm, llm_plans))
        else:
            outcomes.extend(_run_b_llm(it) for it in llm_plans)

    return outcomes
