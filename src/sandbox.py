"""Sandboxed execution of patches and tests.

Preferred: Docker (python:3.11-slim, non-root, --network none, --memory 512m, timeout).
Fallback: a temp directory plus a subprocess (with a network namespace and a memory limit
when the OS allows it). Every run works on a fresh temp copy of the repo.
"""
from __future__ import annotations

import contextlib
import difflib
import os
import re
try:
    import resource
except ImportError:  # Windows
    resource = None  # type: ignore[assignment]
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Dict, Iterator, List, Optional, Sequence

IGNORED = shutil.ignore_patterns("__pycache__", ".pytest_cache", "*.pyc", ".junit.xml")
GIT_ENV = {
    "GIT_AUTHOR_NAME": "coding-task-factory",
    "GIT_AUTHOR_EMAIL": "dev@coding-task-factory.local",
    "GIT_COMMITTER_NAME": "coding-task-factory",
    "GIT_COMMITTER_EMAIL": "dev@coding-task-factory.local",
    "GIT_AUTHOR_DATE": "2026-01-01T00:00:00",
    "GIT_COMMITTER_DATE": "2026-01-01T00:00:00",
}


class SandboxError(RuntimeError):
    """Raised when the sandbox cannot be used or set up."""


@dataclass
class RunResult:
    returncode: int
    stdout: str
    stderr: str
    timed_out: bool
    duration_sec: float
    mode: str

    @property
    def ok(self) -> bool:
        return self.returncode == 0 and not self.timed_out


# ----------------------------------------------------------------------------- patches
def make_diff(path: str, old: Optional[str], new: str) -> str:
    """Unified git diff for one file. `old=None` creates a new file. Returns '' if unchanged."""
    if old == new:
        return ""
    new = new if new.endswith("\n") else new + "\n"
    old_lines = [] if old is None else (old if old.endswith("\n") else old + "\n").splitlines(keepends=True)
    body = list(
        difflib.unified_diff(
            old_lines, new.splitlines(keepends=True),
            fromfile="/dev/null" if old is None else f"a/{path}", tofile=f"b/{path}", n=3,
        )
    )
    header = f"diff --git a/{path} b/{path}\n" + ("new file mode 100644\n" if old is None else "")
    return header + "".join(body)


def patch_paths(patch: str) -> List[str]:
    """Paths touched by a unified diff (from the 'diff --git' or '+++ b/' lines), in order."""
    paths: List[str] = []
    for line in patch.splitlines():
        match = re.match(r"diff --git a/(\S+) b/(\S+)", line) or re.match(r"\+\+\+ b/(\S+)", line)
        if match and match.group(match.lastindex) not in paths:
            paths.append(match.group(match.lastindex))
    return paths


def count_changed_lines(patch: str) -> int:
    return sum(
        1 for line in patch.splitlines()
        if (line.startswith("+") and not line.startswith("+++")) or (line.startswith("-") and not line.startswith("---"))
    )


def ensure_git_repo(path: Path) -> None:
    """Make sure `path` is a git repo with an initial commit (deterministic author and date)."""
    if (path / ".git").exists():
        return
    env = {**os.environ, **GIT_ENV}
    for args in (["init", "-q", "-b", "main"], ["add", "-A"], ["commit", "-q", "-m", "Initial commit"]):
        subprocess.run(["git", *args], cwd=path, env=env, check=True, capture_output=True)


# ----------------------------------------------------------------------------- environment checks
@lru_cache(maxsize=1)
def docker_available(image: str = "coding-task-factory-sandbox") -> bool:
    if not shutil.which("docker"):
        return False
    try:
        for cmd in (["docker", "info"], ["docker", "image", "inspect", image]):
            if subprocess.run(cmd, capture_output=True, timeout=15).returncode != 0:
                return False
    except (OSError, subprocess.TimeoutExpired):
        return False
    return True


def docker_available_any() -> bool:
    """True if the Docker daemon answers (no particular image required)."""
    if not shutil.which("docker"):
        return False
    try:
        return subprocess.run(["docker", "info"], capture_output=True, timeout=60).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


@lru_cache(maxsize=1)
def local_network_isolation() -> bool:
    """True if `unshare -rn` (new network namespace) works on this machine."""
    if not shutil.which("unshare"):
        return False
    try:
        return subprocess.run(["unshare", "-rn", "true"], capture_output=True, timeout=10).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


_SANDBOX_SEM = threading.Semaphore(4)
DOCKER_STARTUP_GRACE_SEC = 20


# ----------------------------------------------------------------------------- sandbox
class Sandbox:
    def __init__(
        self,
        mode: str = "auto",
        image: str = "coding-task-factory-sandbox",
        timeout_sec: float = 15,
        memory: str = "512m",
        python_exe: Optional[str] = None,
        regression_timeout_sec: Optional[float] = None,
    ) -> None:
        if mode not in ("docker", "local", "auto"):
            raise ValueError(f"unknown sandbox mode: {mode}")
        self.requested_mode = mode
        self.image = image
        self.timeout_sec = timeout_sec
        self.memory = memory
        self.python_exe = python_exe
        # Time budget for running a repository's whole existing test suite (much larger than one test file).
        self.regression_timeout_sec = max(timeout_sec, regression_timeout_sec or 8 * timeout_sec)
        self._mode: Optional[str] = None

    @classmethod
    def from_settings(cls, sandbox_settings, python_exe: Optional[str] = None, mode: Optional[str] = None) -> "Sandbox":
        """Build a sandbox from a SandboxSettings block (config/settings.yaml)."""
        s = sandbox_settings
        return cls(mode=mode or s.mode, image=s.image, timeout_sec=s.timeout_sec, memory=s.memory,
                   python_exe=python_exe, regression_timeout_sec=getattr(s, "regression_timeout_sec", None))

    @property
    def mode(self) -> str:
        """Resolved mode: 'docker' or 'local'."""
        if self._mode is None:
            if self.requested_mode == "local" or (self.requested_mode == "auto" and self.python_exe is not None):
                self._mode = "local"
            elif docker_available(self.image):
                self._mode = "docker"
            elif self.requested_mode == "docker":
                raise SandboxError("sandbox mode 'docker' requested but Docker (or the image) is unavailable")
            else:
                self._mode = "local"
        return self._mode

    @property
    def network_isolated(self) -> bool:
        return self.mode == "docker" or local_network_isolation()

    # -- workspace --------------------------------------------------------------------
    @contextlib.contextmanager
    def workspace(self, repo: Path, setup_patch: Optional[str] = None) -> Iterator[Path]:
        """Fresh temp copy of `repo` (optionally with a starting-state patch applied)."""
        tmp = Path(tempfile.mkdtemp(prefix="ctf-"))
        try:
            work = tmp / "repo"
            shutil.copytree(repo, work, ignore=IGNORED)
            ensure_git_repo(work)
            if setup_patch:
                result = self.apply_patch(work, setup_patch)
                if not result.ok:
                    raise SandboxError(f"starting-state patch does not apply: {result.stderr.strip()}")
            yield work
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    # -- patches ----------------------------------------------------------------------
    def apply_patch(self, workdir: Path, patch_text: str) -> RunResult:
        """`git apply` a unified diff inside `workdir` (text edits only; no code is executed)."""
        start = time.monotonic()
        if not patch_text.strip():
            return RunResult(1, "", "empty patch", False, 0.0, self.mode)
        for path in patch_paths(patch_text):
            if path.startswith("/") or ".." in Path(path).parts:
                return RunResult(1, "", f"unsafe path in patch: {path}", False, 0.0, self.mode)
        patch_file = workdir.parent / f"{uuid.uuid4().hex}.patch"
        patch_file.write_text(patch_text if patch_text.endswith("\n") else patch_text + "\n", encoding="utf-8", newline="\n")
        try:
            proc = subprocess.run(
                ["git", "apply", "--whitespace=nowarn", str(patch_file)],
                cwd=workdir, capture_output=True, text=True, timeout=self.timeout_sec,
            )
            return RunResult(proc.returncode, proc.stdout, proc.stderr, False, time.monotonic() - start, self.mode)
        except subprocess.TimeoutExpired:
            return RunResult(124, "", "git apply timed out", True, time.monotonic() - start, self.mode)
        finally:
            patch_file.unlink(missing_ok=True)

    # -- execution --------------------------------------------------------------------
    def run_in_container(self, workdir: Path, cmd: Sequence[str], timeout_sec: Optional[float] = None) -> RunResult:
        """Run `cmd` (use 'python' for the interpreter) in `workdir`, with a timeout."""
        timeout = timeout_sec or self.timeout_sec
        with _SANDBOX_SEM:
            if self.mode == "docker":
                return self._run_docker(workdir, list(cmd), timeout)
            return self._run_local(workdir, list(cmd), timeout)

    def _run_local(self, workdir: Path, cmd: List[str], timeout: float) -> RunResult:
        py = self.python_exe or sys.executable
        argv = [py if c == "python" else c for c in cmd]
        if local_network_isolation():
            argv = ["unshare", "-rn", *argv]
        env = {
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "HOME": str(workdir.parent),
            "LANG": "C.UTF-8",
            "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONHASHSEED": "0",
            # Third-party pytest plugins (langsmith, anyio, pytest-cov, ...) add seconds of startup per run
            # and are never needed by generated tests.
            "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
        }
        if os.name == "nt":  # Windows subprocesses need these to start reliably (sockets, temp dirs, user lookup)
            for key in ("SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "TEMP", "TMP", "USERPROFILE", "USERNAME", "PATHEXT", "COMSPEC"):
                if os.environ.get(key):
                    env[key] = os.environ[key]
        if (workdir / "src").is_dir() and not (workdir / "src" / "__init__.py").exists():
            env["PYTHONPATH"] = str(workdir / "src")
        limit = _parse_memory(self.memory)

        def set_limits() -> None:
            if resource is not None:
                resource.setrlimit(resource.RLIMIT_AS, (limit, limit))

        start = time.monotonic()
        popen_kwargs: dict = dict(
            cwd=workdir, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            # never inherit the parent's stdin: under Streamlit it is an open pipe, and a test that reads
            # stdin would block forever instead of failing fast
            stdin=subprocess.DEVNULL,
        )
        if os.name != "nt":
            popen_kwargs["start_new_session"] = True
            if resource is not None:
                popen_kwargs["preexec_fn"] = set_limits
        proc = subprocess.Popen(argv, **popen_kwargs)
        timed_out = False
        try:
            out, err = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            with contextlib.suppress(ProcessLookupError, OSError):
                if os.name != "nt":
                    os.killpg(proc.pid, signal.SIGKILL)
                else:
                    proc.kill()
            out, err = proc.communicate()
        return RunResult(
            124 if timed_out else proc.returncode, out or "", err or "", timed_out, time.monotonic() - start, "local"
        )

    def _run_docker(self, workdir: Path, cmd: List[str], timeout: float) -> RunResult:
        if os.name != "nt":
            subprocess.run(["chmod", "-R", "a+rwX", str(workdir)], check=False)  # container user is not the host user
        name = f"ctf-{uuid.uuid4().hex[:12]}"
        argv = [
            "docker", "run", "--rm", "--name", name, "--network", "none", "--memory", self.memory,
            "--pids-limit", "256", "--cpus", "1", "--user", "1000:1000", "--cap-drop", "ALL",
            "--security-opt", "no-new-privileges", "--tmpfs", "/tmp", "-e", "PYTEST_DISABLE_PLUGIN_AUTOLOAD=1",
            *(["-e", "PYTHONPATH=/work/src"] if (workdir / "src").is_dir() and not (workdir / "src" / "__init__.py").exists() else []),
            "-v", f"{workdir}:/work", "-w", "/work", self.image, *cmd,
        ]
        start = time.monotonic()
        try:
            # Container start-up (slow on Docker Desktop for Windows/Mac) must not eat into the test's time budget.
            proc = subprocess.run(argv, capture_output=True, text=True, timeout=timeout + DOCKER_STARTUP_GRACE_SEC)
            return RunResult(proc.returncode, proc.stdout, proc.stderr, False, time.monotonic() - start, "docker")
        except subprocess.TimeoutExpired as exc:
            subprocess.run(["docker", "kill", name], capture_output=True)
            out = exc.stdout.decode() if isinstance(exc.stdout, bytes) else (exc.stdout or "")
            err = exc.stderr.decode() if isinstance(exc.stderr, bytes) else (exc.stderr or "")
            return RunResult(124, out, err, True, time.monotonic() - start, "docker")


def _parse_memory(value: str) -> int:
    match = re.fullmatch(r"(\d+)([kmg]?)", value.lower())
    if not match:
        raise ValueError(f"bad memory value: {value}")
    return int(match.group(1)) * {"": 1, "k": 1024, "m": 1024**2, "g": 1024**3}[match.group(2)]


# ----------------------------------------------------------------------------- pytest runner
@dataclass
class TestIssue:
    test_id: str
    kind: str      # "failure" (test body failed) or "error" (collection/setup error)
    message: str


@dataclass
class PytestResult:
    returncode: int
    timed_out: bool
    passed: int
    failed: int
    errors: int
    issues: List[TestIssue]
    outcomes: Dict[str, str]     # test id -> passed|failed|error|skipped (used to compare runs)
    stdout: str
    stderr: str
    duration_sec: float
    mode: str

    @property
    def all_passed(self) -> bool:
        return self.returncode == 0 and not self.timed_out and self.passed > 0

    def signature(self) -> tuple:
        """Comparable summary of a run (used by the flakiness check)."""
        return (self.returncode, self.timed_out, tuple(sorted(self.outcomes.items())))

    def tail(self, chars: int = 2500) -> str:
        text = (self.stdout + ("\n" + self.stderr if self.stderr.strip() else "")).strip()
        return text[-chars:]


def parse_junit(xml_path: Path) -> tuple:
    """Return (outcomes, issues) from a pytest junit xml file; empty if the file is missing."""
    import xml.etree.ElementTree as ET

    outcomes: Dict[str, str] = {}
    issues: List[TestIssue] = []
    if not xml_path.exists():
        return outcomes, issues
    try:
        root = ET.parse(xml_path).getroot()
    except ET.ParseError:
        return outcomes, issues
    for case in root.iter("testcase"):
        test_id = f"{case.get('classname', '')}::{case.get('name', '')}"
        bad = case.find("failure")
        err = case.find("error")
        if bad is not None:
            outcomes[test_id] = "failed"
            issues.append(TestIssue(test_id, "failure", bad.get("message", "")))
        elif err is not None:
            outcomes[test_id] = "error"
            issues.append(TestIssue(test_id, "error", err.get("message", "")))
        elif case.find("skipped") is not None:
            outcomes[test_id] = "skipped"
        else:
            outcomes[test_id] = "passed"
    return outcomes, issues


def run_pytest(
    box: Sandbox, workdir: Path, targets: Sequence[str] = (), timeout_sec: Optional[float] = None, retry_on_timeout: bool = True,
) -> PytestResult:
    """Run pytest in the sandbox and summarise the result.

    A timeout is retried once with double the budget: on a loaded machine (several sandboxes in parallel,
    antivirus, a cold disk) a healthy run can exceed the limit, and a spurious timeout would wrongly fail a gate.
    A genuine hang still times out on the retry.
    """
    junit = workdir / ".junit.xml"
    junit.unlink(missing_ok=True)
    cmd = ["python", "-m", "pytest", "-q", "--tb=short", "-p", "no:cacheprovider", "--junitxml=.junit.xml", *targets]
    res = box.run_in_container(workdir, cmd, timeout_sec=timeout_sec)
    if res.timed_out and retry_on_timeout:
        junit.unlink(missing_ok=True)
        res = box.run_in_container(workdir, cmd, timeout_sec=2 * (timeout_sec or box.timeout_sec))
    outcomes, issues = parse_junit(junit)
    junit.unlink(missing_ok=True)
    values = list(outcomes.values())
    return PytestResult(
        returncode=res.returncode, timed_out=res.timed_out,
        passed=values.count("passed"), failed=values.count("failed"), errors=values.count("error"),
        issues=issues, outcomes=outcomes, stdout=res.stdout, stderr=res.stderr,
        duration_sec=res.duration_sec, mode=res.mode,
    )
