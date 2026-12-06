"""Resolve a local path or Git repository URL (with optional @ref) into a local checkout."""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import uuid
from pathlib import Path
from typing import Optional, Sequence, Tuple
from urllib.parse import urlparse

from src.schemas import ROOT, RepoSourceSettings


class RepoSourceError(ValueError):
    """Invalid, disallowed, or unreachable repository source."""


def is_git_url(spec: str) -> bool:
    """True when `spec` looks like a remote or file:// Git URL rather than a local filesystem path."""
    s = spec.strip()
    if s.startswith("git@"):
        return True
    parsed = urlparse(s)
    return parsed.scheme.lower() in ("https", "http", "file", "ssh", "git")


def parse_repo_spec(spec: str, ref: Optional[str] = None) -> Tuple[str, Optional[str]]:
    """Split optional '@<ref>' suffix from a URL; explicit `ref` overrides '@<ref>'."""
    s = spec.strip()
    parsed_ref: Optional[str] = None
    if is_git_url(s):
        parsed = urlparse(s)
        if "@" in parsed.path:
            clean_path, _, parsed_ref = parsed.path.rpartition("@")
            if clean_path:
                s = parsed._replace(path=clean_path).geturl()
    return s, (ref.strip() if ref and ref.strip() else parsed_ref)


def validate_git_url(
    url: str, allowed_hosts: Sequence[str], allow_file: bool = False,
) -> Tuple[str, str, str]:
    """Validate URL scheme, host, and absence of credentials. Returns (owner, name, clean_url)."""
    if url.startswith("git@"):
        raise RepoSourceError("SSH git@ URLs are not allowed; use https://")
    parsed = urlparse(url)
    if parsed.username or parsed.password or "@" in parsed.netloc:
        raise RepoSourceError("credentials in repository URL are not allowed")
    scheme = parsed.scheme.lower()
    if scheme == "file":
        if not allow_file:
            raise RepoSourceError("file:// repository URLs are only allowed in tests")
        raw_name = Path(parsed.path.rstrip("/")).name
        name = raw_name[:-4] if raw_name.endswith(".git") else (raw_name or "repo")
        return "local", name, url
    if scheme != "https":
        raise RepoSourceError(f"unsupported URL scheme '{scheme}'; only https:// is allowed")
    host = (parsed.hostname or "").lower()
    allowed = {h.lower() for h in allowed_hosts}
    if host not in allowed:
        raise RepoSourceError(f"host '{host}' is not in allowed_hosts ({', '.join(sorted(allowed))})")
    parts = [p for p in parsed.path.strip("/").split("/") if p]
    if len(parts) < 2:
        raise RepoSourceError(f"repository URL must include owner and repo name: {url}")
    owner, name = parts[0], parts[1]
    if name.endswith(".git"):
        name = name[:-4]
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", owner) or not re.fullmatch(r"[A-Za-z0-9_.-]+", name):
        raise RepoSourceError(f"invalid owner or repository name in URL: {url}")
    return owner, name, url


def git_head(repo: Path) -> str:
    """Return HEAD commit SHA for `repo`, or 'unknown' if not a git repo."""
    try:
        proc = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True, timeout=30)
        if proc.returncode == 0 and proc.stdout.strip():
            return proc.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        pass
    return "unknown"


def _dir_size_bytes(path: Path) -> int:
    return sum(p.stat().st_size for p in path.rglob("*") if p.is_file())


def _safe_clone(url: str, dest: Path, ref: Optional[str], timeout_sec: float) -> None:
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    base_cmd = ["git", "clone", "--depth", "1", "-c", "core.hooksPath=/dev/null", "--no-recurse-submodules"]
    try:
        if ref:
            branch_proc = subprocess.run(
                [*base_cmd, "--branch", ref, url, str(dest)],
                capture_output=True, text=True, timeout=timeout_sec, env=env,
            )
            if branch_proc.returncode == 0:
                return
            if dest.exists():
                shutil.rmtree(dest, ignore_errors=True)
        proc = subprocess.run([*base_cmd, url, str(dest)], capture_output=True, text=True, timeout=timeout_sec, env=env)
        if proc.returncode != 0:
            raise RepoSourceError(f"git clone failed: {proc.stderr.strip() or proc.stdout.strip()}")
        if ref:
            fetch = subprocess.run(
                ["git", "fetch", "--depth", "1", "origin", ref],
                cwd=dest, capture_output=True, text=True, timeout=timeout_sec, env=env,
            )
            if fetch.returncode != 0:
                raise RepoSourceError(f"git fetch ref '{ref}' failed: {fetch.stderr.strip()}")
            co = subprocess.run(
                ["git", "checkout", "FETCH_HEAD"],
                cwd=dest, capture_output=True, text=True, timeout=timeout_sec, env=env,
            )
            if co.returncode != 0:
                raise RepoSourceError(f"git checkout '{ref}' failed: {co.stderr.strip()}")
    except subprocess.TimeoutExpired as exc:
        raise RepoSourceError(f"git clone timed out after {timeout_sec}s") from exc


def resolve_repo(
    spec: str,
    workspace_dir: Path | str = ROOT / "workspace",
    ref: Optional[str] = None,
    settings: Optional[RepoSourceSettings] = None,
    allow_file: bool = False,
) -> Path:
    """Resolve a local path or Git URL into a local Path (cloning into workspace/<owner>__<name>/<commit>)."""
    cfg = settings or RepoSourceSettings()
    clean_spec, target_ref = parse_repo_spec(spec, ref=ref)
    if not is_git_url(clean_spec):
        p = Path(clean_spec)
        resolved = p.resolve() if p.is_absolute() else (ROOT / p).resolve()
        if not resolved.exists():
            raise RepoSourceError(f"repository path does not exist: {resolved}")
        return resolved

    owner, name, url = validate_git_url(clean_spec, cfg.allowed_hosts, allow_file=allow_file)
    ws = Path(workspace_dir)
    if not ws.is_absolute():
        ws = (ROOT / ws).resolve()
    ws.mkdir(parents=True, exist_ok=True)

    tmp_dest = ws / f".tmp-clone-{uuid.uuid4().hex[:10]}"
    try:
        _safe_clone(url, tmp_dest, target_ref, cfg.clone_timeout_sec)
        size_mb = _dir_size_bytes(tmp_dest) / (1024 * 1024)
        if size_mb > cfg.max_repo_mb:
            raise RepoSourceError(f"repository size ({size_mb:.1f} MB) exceeds max_repo_mb ({cfg.max_repo_mb} MB)")
        commit = git_head(tmp_dest)
        if commit == "unknown":
            raise RepoSourceError("cloned repository has no HEAD commit")
        final_dest = ws / f"{owner}__{name}" / commit
        if (final_dest / ".git").exists():
            return final_dest
        final_dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(tmp_dest), str(final_dest))
        return final_dest
    finally:
        if tmp_dest.exists():
            shutil.rmtree(tmp_dest, ignore_errors=True)
