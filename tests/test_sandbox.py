import shutil
from pathlib import Path

import pytest

from src import sandbox as sb
from src.sandbox import Sandbox, SandboxError, make_diff, patch_paths

REPO = Path(__file__).resolve().parents[1] / "repos" / "sample-shop-api"
needs_docker = pytest.mark.skipif(not sb.docker_available(), reason="Docker or sandbox image not available")


@pytest.fixture
def box():
    return Sandbox(mode="local", timeout_sec=15)


def test_workspace_is_a_fresh_copy_and_cleaned_up(box):
    with box.workspace(REPO) as work:
        (work / "shop" / "pricing.py").write_text("# changed\n")
        kept = work
        assert (work / ".git").exists()
    assert not kept.exists()
    assert "changed" not in (REPO / "shop" / "pricing.py").read_text()


def test_run_in_container_captures_output(box):
    with box.workspace(REPO) as work:
        res = box.run_in_container(work, ["python", "-c", "print('hi')"])
    assert res.ok and res.stdout.strip() == "hi" and res.mode == "local"


def test_timeout_is_enforced(box):
    with box.workspace(REPO) as work:
        res = box.run_in_container(work, ["python", "-c", "import time; time.sleep(30)"], timeout_sec=1)
    assert res.timed_out and not res.ok and res.duration_sec < 6


def test_existing_repo_tests_pass_inside_sandbox(box):
    with box.workspace(REPO) as work:
        res = box.run_in_container(work, ["python", "-m", "pytest", "-q", "-p", "no:cacheprovider"])
    assert res.ok, res.stdout + res.stderr


def test_apply_good_patch(box):
    path = "shop/pricing.py"
    old = (REPO / path).read_text()
    patch = make_diff(path, old, old.replace("FLAT_SHIPPING_CENTS = 499", "FLAT_SHIPPING_CENTS = 599"))
    with box.workspace(REPO) as work:
        res = box.apply_patch(work, patch)
        assert res.ok, res.stderr
        assert "FLAT_SHIPPING_CENTS = 599" in (work / path).read_text()


def test_bad_patch_is_rejected(box):
    with box.workspace(REPO) as work:
        garbage = box.apply_patch(work, "this is not a patch")
        wrong_context = box.apply_patch(
            work, "diff --git a/shop/pricing.py b/shop/pricing.py\n--- a/shop/pricing.py\n+++ b/shop/pricing.py\n"
            "@@ -1,2 +1,2 @@\n-nothing like the file\n+replacement\n context that is not there\n",
        )
        empty = box.apply_patch(work, "")
    assert not garbage.ok and garbage.stderr
    assert not wrong_context.ok and wrong_context.stderr
    assert not empty.ok


def test_patch_with_path_traversal_is_rejected(box):
    patch = make_diff("../evil.py", None, "x = 1\n")
    with box.workspace(REPO) as work:
        res = box.apply_patch(work, patch)
    assert not res.ok and "unsafe" in res.stderr


def test_make_diff_creates_new_file_and_lists_paths(box):
    patch = make_diff("shop/extra.py", None, "VALUE = 1\n")
    assert patch_paths(patch) == ["shop/extra.py"]
    with box.workspace(REPO) as work:
        assert box.apply_patch(work, patch).ok
        assert (work / "shop" / "extra.py").read_text() == "VALUE = 1\n"


def test_no_network_in_sandbox(box):
    if not box.network_isolated:
        pytest.skip("no network isolation available in local mode on this machine")
    code = "import socket; socket.create_connection(('1.1.1.1', 53), timeout=3)"
    with box.workspace(REPO) as work:
        res = box.run_in_container(work, ["python", "-c", code])
    assert not res.ok and ("unreachable" in res.stderr or "OSError" in res.stderr)


def test_auto_mode_falls_back_to_local_without_docker(monkeypatch):
    monkeypatch.setattr(sb, "docker_available", lambda image="x": False)
    assert Sandbox(mode="auto").mode == "local"
    with pytest.raises(SandboxError):
        _ = Sandbox(mode="docker").mode


def test_unknown_mode_rejected():
    with pytest.raises(ValueError):
        Sandbox(mode="vm")


@needs_docker
def test_docker_mode_timeout_and_no_network():
    docker_box = Sandbox(mode="docker", timeout_sec=5)
    assert docker_box.mode == "docker"
    with docker_box.workspace(REPO) as work:
        slow = docker_box.run_in_container(work, ["python", "-c", "import time; time.sleep(30)"], timeout_sec=2)
        net = docker_box.run_in_container(
            work, ["python", "-c", "import socket; socket.create_connection(('1.1.1.1', 53), timeout=3)"]
        )
    assert slow.timed_out and not net.ok
