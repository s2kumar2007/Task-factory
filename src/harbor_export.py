"""Export saved tasks as Harbor task packages and validate them with `harbor run` (nop / oracle).

Package layout (Harbor 0.25.x, schema_version 1.4):

    <task>/
      instruction.md            the only file the evaluated coding agent sees
      task.toml                 metadata incl. repository, 40-char base_commit and licence
      environment/Dockerfile    builds the repository at base_commit with its own test dependencies
      solution/solve.sh         oracle: applies solution/solution.patch
      solution/solution.patch
      tests/test.sh             verifier: feature tests + existing suite -> /logs/verifier/reward.txt
      tests/compute_reward.py   reward rules (regression failure -> 0, else share of feature tests passing)
      tests/test_task.py        new feature tests (name from package_layout.test_file)
      tests/fail_to_pass.json   feature test node ids (fail at base, pass with the solution)
      tests/pass_to_pass.json   existing test node ids that pass before and after the solution

FAIL_TO_PASS / PASS_TO_PASS are computed inside the task's own Docker image (the environment Harbor will use),
falling back to the local sandbox when Docker is unavailable.
"""
from __future__ import annotations

import hashlib
import importlib.metadata
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Dict, List, Optional

from src.analyzer import detect_test_dir
from src.bank import TaskBank
from src.harbor_assets.compute_reward import parse_pytest_ra
from src.sandbox import docker_available_any
from src.schemas import ROOT, HarborSettings, PackageLayoutSettings
from src.validators import load_task_dir

ASSETS = Path(__file__).resolve().parent / "harbor_assets"
PYTEST_RA = "python -m pytest -rA -q -p no:cacheprovider --tb=short"


class HarborExportError(RuntimeError):
    pass


# ----------------------------------------------------------------------------- repository facts
@dataclass
class RepoFacts:
    path: Path
    url: str
    owner_name: str
    commit: str
    license: str
    test_dir: str
    install_requirements: List[str] = field(default_factory=list)


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True)
    return proc.stdout.strip() if proc.returncode == 0 else ""


def _pyproject(repo: Path) -> dict:
    p = repo / "pyproject.toml"
    if not p.exists():
        return {}
    import tomllib
    try:
        return tomllib.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return {}


def pinned_pytest(repo: Path) -> str:
    """pytest requirement pinned to the repo's lock file, else to the version the pipeline validated with."""
    for lock in ("uv.lock", "poetry.lock", "pdm.lock"):
        lp = repo / lock
        if lp.exists():
            m = re.search(r'name = "pytest"\s*\nversion = "([^"]+)"', lp.read_text(encoding="utf-8", errors="replace"))
            if m:
                return f"pytest=={m.group(1)}"
    for req in sorted(list(repo.glob("requirements*.txt")) + list(repo.glob("requirements/*.txt"))):
        m = re.search(r"^pytest==([^\s;#]+)", req.read_text(encoding="utf-8", errors="replace"), re.M)
        if m:
            return f"pytest=={m.group(1)}"
    return f"pytest=={importlib.metadata.version('pytest')}"


def test_requirements(repo: Path) -> List[str]:
    """Test dependencies declared by the repo itself (dependency-groups / optional-dependencies), pytest pinned."""
    data = _pyproject(repo)
    groups = data.get("dependency-groups", {}) or {}
    extras = (data.get("project", {}) or {}).get("optional-dependencies", {}) or {}
    reqs: List[str] = []
    for table in (groups, extras):
        for key in ("tests", "test", "testing"):
            for dep in table.get(key, []) or []:
                if isinstance(dep, str) and dep not in reqs:
                    reqs.append(dep)
    pin = pinned_pytest(repo)
    reqs = [d for d in reqs if not re.match(r"^pytest(\s|$|[<>=!~;\[])", d)]
    return [pin, *reqs]


def repo_facts(repo: Path) -> RepoFacts:
    repo = Path(repo)
    url = _git(repo, "remote", "get-url", "origin")
    commit = _git(repo, "rev-parse", "HEAD")
    if not re.fullmatch(r"[0-9a-f]{40}", commit or ""):
        raise HarborExportError(f"{repo} is not a git checkout with a resolvable HEAD commit")
    if not url:
        raise HarborExportError(f"{repo} has no 'origin' remote; Harbor environments clone the repository by URL")
    m = re.search(r"[:/]([^/:]+)/([^/]+?)(?:\.git)?/?$", url)
    owner_name = f"{m.group(1)}/{m.group(2)}" if m else repo.name
    lic = (_pyproject(repo).get("project", {}) or {}).get("license", "")
    if isinstance(lic, dict):
        lic = lic.get("text") or lic.get("file") or ""
    if not lic:
        for name in ("LICENSE", "LICENSE.txt", "LICENSE.md", "COPYING"):
            if (repo / name).exists():
                lic = f"see {name}"
                break
    test_dir = detect_test_dir(repo) or "."
    return RepoFacts(repo, url, owner_name, commit, str(lic or "unknown"), test_dir, test_requirements(repo))


# ----------------------------------------------------------------------------- file templates
def dockerfile(facts: RepoFacts, h: HarborSettings) -> str:
    reqs = " ".join(f'"{r}"' for r in facts.install_requirements)
    return f"""# Repository {facts.owner_name} at commit {facts.commit} (unmodified), with its own test dependencies.
FROM {h.base_image}
RUN apt-get update && apt-get install -y --no-install-recommends git ca-certificates \\
 && rm -rf /var/lib/apt/lists/*
WORKDIR {h.workdir}
RUN git init -q . \\
 && git remote add origin {facts.url} \\
 && git fetch -q --depth 1 origin {facts.commit} \\
 && git checkout -q FETCH_HEAD \\
 && test "$(git rev-parse HEAD)" = "{facts.commit}"
RUN pip install --no-cache-dir -e . {reqs}
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONHASHSEED=0
"""


def solve_sh(h: HarborSettings) -> str:
    return f"""#!/bin/bash
# Oracle: apply the reference implementation to the unmodified repository.
set -euo pipefail
cd {h.workdir}
git apply --whitespace=nowarn /solution/solution.patch
echo "reference solution applied"
"""


def test_sh(facts: RepoFacts, test_file: str, h: HarborSettings) -> str:
    targets = f"{facts.test_dir} {test_file}" if facts.test_dir != "." else test_file
    return f"""#!/bin/bash
# Verifier: run the new feature tests and the existing regression suite, then compute the reward.
set -uo pipefail
mkdir -p /logs/verifier
echo 0 > /logs/verifier/reward.txt        # never trust a reward file written during the agent run
cd {h.workdir}
cp /tests/{test_file} {h.workdir}/{test_file}
{PYTEST_RA} {targets} > /logs/verifier/pytest.log 2>&1
python /tests/compute_reward.py /logs/verifier/pytest.log /tests/fail_to_pass.json /tests/pass_to_pass.json /logs/verifier/reward.txt
"""


def task_toml(task_id: str, meta: dict, facts: RepoFacts, h: HarborSettings, f2p: List[str], p2p_count: int) -> str:
    def q(v: object) -> str:
        return json.dumps(str(v))

    target_files = ", ".join(q(f) for f in meta.get("target_files", []))
    return f"""schema_version = "1.4"
base_commit = {q(facts.commit)}
source = {q(facts.url)}
artifacts = []

[task]
name = {q(f"{h.org}/{task_id}")}
version = "1.0.0"
description = {q(f"{meta.get('category', 'feature')} task for {facts.owner_name}")}
keywords = [{q(facts.owner_name.split('/')[-1])}, {q(meta.get('category', 'feature'))}, "feature-development"]

[metadata]
repository = {q(facts.owner_name)}
repository_url = {q(facts.url)}
base_commit = {q(facts.commit)}
license = {q(facts.license)}
task_type = "feature-development"
category = {q(meta.get('category', ''))}
difficulty = {q(meta.get('difficulty', ''))}
target_files = [{target_files}]
fail_to_pass_count = {len(f2p)}
pass_to_pass_count = {p2p_count}
generator = "coding-task-factory"
generator_provider = {q(meta.get('provider') or '')}
generator_model = {q(meta.get('model') or '')}

[verifier]
timeout_sec = {float(h.verifier_timeout_sec)}
environment_mode = "shared"

[agent]
timeout_sec = {float(h.agent_timeout_sec)}

[environment]
network_mode = {q(h.network_mode)}
build_timeout_sec = {float(h.build_timeout_sec)}
os = "linux"
cpus = {int(h.cpus)}
memory_mb = {int(h.memory_mb)}
workdir = {q(h.workdir)}
"""


# ----------------------------------------------------------------------------- test-id computation
class _DockerRunner:
    """Runs scripts inside the task environment image (built once per repository commit)."""

    def __init__(self, env_dir: Path, facts: RepoFacts, echo: Callable[[str], None], timeout: float) -> None:
        digest = hashlib.sha1(env_dir.joinpath("Dockerfile").read_bytes()).hexdigest()[:12]
        self.tag = f"ctf-harbor-env:{digest}"
        self.timeout = timeout
        if subprocess.run(["docker", "image", "inspect", self.tag], capture_output=True).returncode != 0:
            echo(f"  building task environment image {self.tag} (repository {facts.owner_name}@{facts.commit[:12]})...")
            proc = subprocess.run(["docker", "build", "-q", "-t", self.tag, str(env_dir)], capture_output=True, text=True, timeout=timeout)
            if proc.returncode != 0:
                raise HarborExportError(f"docker build failed:\n{(proc.stderr or proc.stdout)[-1500:]}")

    def run(self, script: str, mount: Optional[Path] = None) -> str:
        argv = ["docker", "run", "--rm", "--network", "none"]
        if mount is not None:
            argv += ["-v", f"{mount}:/task:ro"]
        argv += [self.tag, "bash", "-c", script]
        proc = subprocess.run(argv, capture_output=True, text=True, timeout=self.timeout, encoding="utf-8", errors="replace")
        return proc.stdout + proc.stderr


def _split(out: str, marker: str) -> str:
    parts = out.split(f"=====[{marker}]=====")
    return parts[1].split("=====[", 1)[0] if len(parts) > 1 else ""


def compute_test_ids_docker(runner: _DockerRunner, pkg: Path, facts: RepoFacts, test_file: str, base_suite: Dict[str, str]):
    targets = f"{facts.test_dir} {test_file}" if facts.test_dir != "." else test_file
    script = f"""cd /app 2>/dev/null || cd "$(pwd)"
cp /task/tests/{test_file} ./{test_file}
echo "=====[BASE]====="; {PYTEST_RA} {test_file}
git apply --whitespace=nowarn /task/solution/solution.patch || {{ echo "=====[PATCH_FAILED]====="; exit 0; }}
echo "=====[PATCHED]====="; {PYTEST_RA} {targets}
echo "=====[END]====="
"""
    out = runner.run(script, mount=pkg)
    if "=====[PATCH_FAILED]=====" in out:
        raise HarborExportError("solution.patch does not apply inside the task environment")
    base, patched = parse_pytest_ra(_split(out, "BASE")), parse_pytest_ra(_split(out, "PATCHED"))
    f2p = sorted(t for t, st in patched.items() if t.startswith(test_file) and st == "passed" and base.get(t) != "passed")
    p2p = sorted(t for t, st in base_suite.items() if st == "passed" and patched.get(t) == "passed")
    return f2p, p2p


# ----------------------------------------------------------------------------- export
def export_harbor(
    tasks_dir: Path,
    repo: Path,
    out_dir: Path,
    harbor: Optional[HarborSettings] = None,
    package_layout: Optional[PackageLayoutSettings] = None,
    tracks: Optional[List[str]] = None,
    use_docker: Optional[bool] = None,
    echo: Callable[[str], None] = print,
    only: Optional[List[str]] = None,
) -> List[Path]:
    """Write one Harbor package per saved task (feature tracks only). Returns the package directories.
    `only` limits the export to those task ids; a full export also removes packages of tasks no longer in the bank."""
    h = harbor or HarborSettings()
    lay = package_layout or PackageLayoutSettings()
    facts = repo_facts(repo)
    bank = TaskBank(tasks_dir, layout=lay)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    test_file = lay.test_file
    allowed = set(tracks or ["A"])

    docker_ok = docker_available_any() if use_docker is None else use_docker
    if not docker_ok:
        raise HarborExportError("Docker is required: Harbor builds and verifies every task inside Docker")

    packages: List[Path] = []
    runner: Optional[_DockerRunner] = None
    base_suite: Dict[str, str] = {}
    task_dirs = bank.task_dirs()
    if only is None:
        keep = {d.name for d in task_dirs}
        for stale in [d for d in out_dir.iterdir() if d.is_dir() and (d / "task.toml").exists() and d.name not in keep]:
            shutil.rmtree(stale, ignore_errors=True)
            echo(f"  [removed] {stale.name}: no longer in the task bank")
    else:
        task_dirs = [d for d in task_dirs if d.name in set(only)]
    for task_dir in task_dirs:
        meta = json.loads((task_dir / lay.metadata_json_file).read_text(encoding="utf-8"))
        cand = load_task_dir(task_dir, layout=lay)
        if cand.track not in allowed:
            echo(f"  [skip] {cand.task_id}: track {cand.track} is not exported (allowed: {sorted(allowed)})")
            continue
        if cand.setup_patch:
            echo(f"  [skip] {cand.task_id}: starts from a modified repository (setup patch)")
            continue

        pkg = out_dir / cand.task_id
        if pkg.exists():
            shutil.rmtree(pkg)
        for sub in ("environment", "solution", "tests"):
            (pkg / sub).mkdir(parents=True)
        w = lambda rel, text: (pkg / rel).write_text(text, encoding="utf-8", newline="\n")  # noqa: E731
        w("instruction.md", cand.prompt_md.rstrip() + "\n")
        w("environment/Dockerfile", dockerfile(facts, h))
        w("solution/solve.sh", solve_sh(h))
        w("solution/solution.patch", cand.solution_patch if cand.solution_patch.endswith("\n") else cand.solution_patch + "\n")
        w("tests/test.sh", test_sh(facts, test_file, h))
        w(f"tests/{test_file}", cand.test_code)
        shutil.copy2(ASSETS / "compute_reward.py", pkg / "tests" / "compute_reward.py")

        if runner is None:
            runner = _DockerRunner(pkg / "environment", facts, echo, timeout=h.build_timeout_sec)
            echo(f"  running the existing suite at base commit {facts.commit[:12]} in the task environment...")
            base_suite = parse_pytest_ra(runner.run(f"{PYTEST_RA} {facts.test_dir if facts.test_dir != '.' else ''}"))
            if not any(st == "passed" for st in base_suite.values()):
                raise HarborExportError("the existing test suite does not pass at the base commit inside the task environment")
        f2p, p2p = compute_test_ids_docker(runner, pkg, facts, test_file, base_suite)
        if not f2p:
            shutil.rmtree(pkg)
            echo(f"  [skip] {cand.task_id}: no feature test fails before and passes after the solution in the task environment")
            continue
        w("tests/fail_to_pass.json", json.dumps(f2p, indent=2) + "\n")
        w("tests/pass_to_pass.json", json.dumps(p2p, indent=2) + "\n")
        w("task.toml", task_toml(cand.task_id, meta, facts, h, f2p, len(p2p)))
        packages.append(pkg)
        echo(f"  [harbor] {cand.task_id}: {len(f2p)} fail-to-pass, {len(p2p)} pass-to-pass")
    return packages


# ----------------------------------------------------------------------------- harbor run (nop / oracle)
RUNNER_DOCKERFILE_DIR = ROOT / "docker" / "harbor-runner"
DOCKER_RUNNER_PREFIX = "docker:"


def _native_harbor_cli(configured: Optional[str] = None) -> Optional[str]:
    candidates = [configured] if configured else []
    candidates += [shutil.which("harbor")]
    for venv in (ROOT / ".venv-harbor",):
        candidates += [str(venv / "Scripts" / "harbor.exe"), str(venv / "bin" / "harbor")]
    for c in candidates:
        if c and Path(c).exists():
            return c
    return None


def ensure_runner_image(image: str, echo: Callable[[str], None] = print) -> bool:
    """Make sure the Harbor runner image exists, building it from docker/harbor-runner if needed."""
    try:
        if subprocess.run(["docker", "image", "inspect", image], capture_output=True, timeout=60).returncode == 0:
            return True
        if not (RUNNER_DOCKERFILE_DIR / "Dockerfile").exists():
            return False
        echo(f"  building the Harbor runner image {image} (one time)...")
        proc = subprocess.run(["docker", "build", "-t", image, str(RUNNER_DOCKERFILE_DIR)], capture_output=True, text=True,
                              timeout=1800, encoding="utf-8", errors="replace")
        if proc.returncode != 0:
            echo(f"  runner image build failed:\n{proc.stderr[-1500:]}")
        return proc.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def find_harbor_cli(configured: Optional[str] = None, runner: str = "auto", image: str = "ctf-harbor-runner:0.25.0",
                    echo: Callable[[str], None] = print) -> Optional[str]:
    """How to run Harbor: a native executable path, or "docker:<image>" (Harbor in a Linux container that drives the
    host's Docker daemon). auto = the container on Windows (the native CLI crashes there), else native first."""
    native = None if runner == "docker" else _native_harbor_cli(configured)
    if runner == "local" or (native and (runner != "auto" or os.name != "nt")):
        return native
    from src.sandbox import docker_available_any

    if docker_available_any() and ensure_runner_image(image, echo):
        return DOCKER_RUNNER_PREFIX + image
    return native


def docker_host_path(path: Path) -> str:
    """The path Docker Desktop's daemon knows a host folder by (C:\\x -> /run/desktop/mnt/host/c/x); identity elsewhere."""
    p = Path(path).resolve()
    if os.name == "nt" and p.drive:
        return "/run/desktop/mnt/host/" + p.drive[0].lower() + p.as_posix()[2:]
    return p.as_posix()


def _harbor_argv(cli: str, task_dir: Path, out: Path, agent: str) -> List[str]:
    tail = ["-a", agent, "-k", "1", "--no-delete", "-y"]
    if not cli.startswith(DOCKER_RUNNER_PREFIX):
        return [cli, "run", "-p", str(task_dir), "-o", str(out), *tail]
    image = cli[len(DOCKER_RUNNER_PREFIX):]
    mounts: List[str] = []
    for d in dict.fromkeys([Path(task_dir).resolve().parent, Path(out).resolve().parent]):
        mounts += ["-v", f"{d}:{docker_host_path(d)}"]   # same path inside and on the daemon, so Harbor's bind mounts resolve
    sock = "/var/run/docker.sock"
    return ["docker", "run", "--rm", "-v", f"{sock}:{sock}", *mounts, "-e", "COLUMNS=160", image,
            "run", "-p", docker_host_path(task_dir), "-o", docker_host_path(out), *tail]


def _read_reward(jobs_dir: Path) -> Optional[float]:
    for result in sorted(jobs_dir.rglob("result.json"), key=lambda p: p.stat().st_mtime, reverse=True):
        try:
            data = json.loads(result.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        vr = data.get("verifier_result") if isinstance(data, dict) else None
        if isinstance(vr, dict) and isinstance(vr.get("rewards"), dict) and vr["rewards"]:
            rewards = vr["rewards"]
            return float(rewards.get("reward", next(iter(rewards.values()))))
    return None


def harbor_check(task_dir: Path, agent: str, jobs_root: Path, cli: str, timeout: float = 3600) -> Dict[str, object]:
    """`harbor run -p <task> -a <agent> -k 1 -o <out> --no-delete -y`; returns {"agent","reward","ok","log"}."""
    out = Path(jobs_root) / task_dir.name / agent
    if out.exists():
        shutil.rmtree(out, ignore_errors=True)
    out.mkdir(parents=True, exist_ok=True)
    env = {**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8", "COLUMNS": "160", "MSYS_NO_PATHCONV": "1"}
    argv = _harbor_argv(cli, task_dir, out, agent)
    try:
        proc = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, env=env, encoding="utf-8", errors="replace")
        log = (proc.stdout + "\n" + proc.stderr)[-4000:]
    except subprocess.TimeoutExpired:
        return {"agent": agent, "reward": None, "ok": False, "log": "harbor run timed out"}
    reward = _read_reward(out)
    expected = 0.0 if agent == "nop" else 1.0
    return {"agent": agent, "reward": reward, "ok": reward is not None and abs(reward - expected) < 1e-9, "log": log}


def merge_validation(results_file: Path, rows: List[Dict[str, object]], out_dir: Path) -> List[Dict[str, object]]:
    """Update harbor_validation.json with `rows`, keeping earlier rows only for packages that still exist."""
    existing: List[Dict[str, object]] = []
    try:
        existing = json.loads(Path(results_file).read_text(encoding="utf-8")) if Path(results_file).exists() else []
    except (OSError, json.JSONDecodeError):
        existing = []
    current = {d.name for d in Path(out_dir).iterdir() if (d / "task.toml").exists()} if Path(out_dir).exists() else set()
    fresh = {r["task_id"]: r for r in rows}
    merged = [r for r in existing if r.get("task_id") in current and r.get("task_id") not in fresh] + list(fresh.values())
    merged.sort(key=lambda r: str(r["task_id"]))
    Path(results_file).parent.mkdir(parents=True, exist_ok=True)
    Path(results_file).write_text(json.dumps(merged, indent=2), encoding="utf-8")
    return merged


def validate_packages(packages: List[Path], jobs_root: Path, cli: str, echo: Callable[[str], None] = print) -> List[Dict[str, object]]:
    """Run the Innodata validation matrix (nop -> 0.0, oracle -> 1.0) on every package."""
    rows: List[Dict[str, object]] = []
    for pkg in packages:
        nop = harbor_check(pkg, "nop", jobs_root, cli)
        oracle = harbor_check(pkg, "oracle", jobs_root, cli)
        row = {"task_id": pkg.name, "nop_reward": nop["reward"], "oracle_reward": oracle["reward"],
               "valid": bool(nop["ok"] and oracle["ok"])}
        if not row["valid"]:
            row["log_tail"] = (nop["log"] if not nop["ok"] else oracle["log"])[-1500:]
        rows.append(row)
        echo(f"  [{'VALID' if row['valid'] else 'INVALID'}] {pkg.name}: nop={nop['reward']} oracle={oracle['reward']}")
    return rows
