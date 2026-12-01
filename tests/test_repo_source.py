import subprocess
from pathlib import Path

import pytest

from src.repo_source import RepoSourceError, git_head, parse_repo_spec, resolve_repo, validate_git_url
from src.schemas import RepoSourceSettings


def _make_bare_remote(tmp_path: Path) -> tuple[Path, str, str]:
    work = tmp_path / "src_repo"
    work.mkdir()
    (work / "pkg").mkdir()
    (work / "pkg" / "__init__.py").write_text("", encoding="utf-8")
    (work / "pkg" / "mod.py").write_text("def f():\n    return 1\n", encoding="utf-8")
    for args in (
        ["init", "-q", "-b", "main"],
        ["config", "user.email", "test@local"],
        ["config", "user.name", "test"],
        ["add", "-A"],
        ["commit", "-q", "-m", "v1"],
    ):
        subprocess.run(["git", *args], cwd=work, check=True)
    sha1 = git_head(work)
    subprocess.run(["git", "tag", "v1.0"], cwd=work, check=True)

    (work / "pkg" / "mod.py").write_text("def f():\n    return 2\n", encoding="utf-8")
    subprocess.run(["git", "add", "-A"], cwd=work, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "v2"], cwd=work, check=True)
    sha2 = git_head(work)

    bare = tmp_path / "remote.git"
    subprocess.run(["git", "clone", "--bare", "-q", str(work), str(bare)], check=True)
    return bare, sha1, sha2


def test_parse_repo_spec_and_url_validation():
    url, ref = parse_repo_spec("https://github.com/octocat/Hello-World.git@v1.0")
    assert url == "https://github.com/octocat/Hello-World.git" and ref == "v1.0"
    assert validate_git_url(url, ["github.com"])[:2] == ("octocat", "Hello-World")

    with pytest.raises(RepoSourceError, match="allowed_hosts"):
        validate_git_url("https://evil.example.com/a/b", ["github.com"])

    with pytest.raises(RepoSourceError, match="credentials"):
        validate_git_url("https://user:secret@github.com/a/b", ["github.com"])

    with pytest.raises(RepoSourceError, match="only allowed in tests"):
        validate_git_url("file:///tmp/repo.git", ["github.com"], allow_file=False)


def test_resolve_repo_clones_bare_remote_and_reuses_checkout(tmp_path):
    bare, sha1, sha2 = _make_bare_remote(tmp_path)
    ws = tmp_path / "workspace"
    url = bare.as_uri()

    p1 = resolve_repo(f"{url}@v1.0", workspace_dir=ws, allow_file=True)
    assert p1.exists() and git_head(p1) == sha1
    assert "return 1" in (p1 / "pkg" / "mod.py").read_text(encoding="utf-8")

    # Reuses existing checkout for same commit
    p1_again = resolve_repo(url, workspace_dir=ws, ref="v1.0", allow_file=True)
    assert p1_again == p1

    # Latest HEAD
    p2 = resolve_repo(url, workspace_dir=ws, allow_file=True)
    assert git_head(p2) == sha2 and p2 != p1


def test_resolve_repo_size_guard(tmp_path):
    bare, _, _ = _make_bare_remote(tmp_path)
    ws = tmp_path / "workspace"
    with pytest.raises(RepoSourceError, match="max_repo_mb"):
        resolve_repo(bare.as_uri(), workspace_dir=ws, settings=RepoSourceSettings(max_repo_mb=0), allow_file=True)
