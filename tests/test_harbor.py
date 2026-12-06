"""Harbor export: reward rule, package templates and how the Harbor CLI is invoked (no Docker needed)."""
import tomllib
from pathlib import Path

from src.harbor_assets.compute_reward import compute_reward, parse_pytest_ra
from src.harbor_export import RepoFacts, _harbor_argv, docker_host_path, dockerfile, solve_sh, task_toml
from src.harbor_export import test_sh as make_test_sh
from src.schemas import HarborSettings

COMMIT = "c06d2d0a6aee6bcc50bd8257be2a4a592f4e75d0"
FACTS = RepoFacts(Path("."), "https://github.com/pallets/click", "pallets/click", COMMIT, "BSD-3-Clause", "tests",
                  ["pytest==9.0.2"])


def test_pytest_ra_summary_is_parsed():
    log = ("PASSED tests/test_basic.py::test_a\nFAILED test_task.py::test_new - AssertionError: x\n"
           "ERROR tests/test_basic.py::test_b - fixture\nXFAIL tests/test_x.py::test_c\nnoise line\n")
    out = parse_pytest_ra(log)
    assert out["tests/test_basic.py::test_a"] == "passed" and out["test_task.py::test_new"] == "failed"
    assert out["tests/test_basic.py::test_b"] == "error" and "noise line" not in out


def test_reward_rule_matches_the_participant_guide():
    f2p = ["test_task.py::t1", "test_task.py::t2"]
    p2p = ["tests/a.py::x", "tests/a.py::y"]
    all_ok = {**{t: "passed" for t in f2p}, **{t: "passed" for t in p2p}}
    assert compute_reward(all_ok, f2p, p2p)["reward"] == 1.0
    half = {**all_ok, "test_task.py::t2": "failed"}
    assert compute_reward(half, f2p, p2p)["reward"] == 0.5
    regression = {**all_ok, "tests/a.py::y": "failed"}
    assert compute_reward(regression, f2p, p2p)["reward"] == 0.0      # any broken existing test -> 0
    missing = {t: "passed" for t in f2p}                                # existing tests not run at all
    assert compute_reward(missing, f2p, p2p)["reward"] == 0.0
    assert compute_reward({}, f2p, p2p)["reward"] == 0.0               # nop agent / nothing ran


def test_package_templates_pin_the_unmodified_base_commit():
    h = HarborSettings()
    meta = {"track": "A", "category": "new-helper", "difficulty": "medium", "target_files": ["src/click/utils.py"]}
    toml = tomllib.loads(task_toml("a-utils-new-helper-s42", meta, FACTS, h, ["test_task.py::t1"], 1436))
    assert toml["schema_version"] == "1.4" and toml["base_commit"] == COMMIT and len(toml["base_commit"]) == 40
    assert toml["metadata"]["license"] == "BSD-3-Clause" and toml["environment"]["workdir"] == h.workdir
    df = dockerfile(FACTS, h)
    assert COMMIT in df and "pallets/click" in df and "pytest==9.0.2" in df
    assert "git apply" in solve_sh(h) and "/solution/" in solve_sh(h)
    ts = make_test_sh(FACTS, "test_task.py", h)
    assert "reward.txt" in ts and "compute_reward.py" in ts and "tests test_task.py" in ts


def test_docker_runner_mounts_folders_at_the_daemon_visible_path(tmp_path):
    task, out = tmp_path / "harbor_tasks" / "t1", tmp_path / "jobs" / "t1" / "nop"
    argv = _harbor_argv("docker:ctf-harbor-runner:0.25.0", task, out, "nop")
    assert argv[:3] == ["docker", "run", "--rm"] and "ctf-harbor-runner:0.25.0" in argv
    assert argv[argv.index("-p") + 1] == docker_host_path(task) and argv[argv.index("-o") + 1] == docker_host_path(out)
    mounts = [argv[i + 1] for i, a in enumerate(argv) if a == "-v"]
    assert any(m.endswith(":" + docker_host_path(task.parent)) for m in mounts)
    assert ["-a", "nop", "-k", "1"] == argv[argv.index("-a"):argv.index("-a") + 4] and "--no-delete" in argv
    native = _harbor_argv("/usr/bin/harbor", task, out, "oracle")
    assert native[:2] == ["/usr/bin/harbor", "run"] and "oracle" in native


def test_docker_host_path_maps_windows_drives(monkeypatch):
    import src.harbor_export as hx

    if hx.os.name == "nt":
        assert docker_host_path(Path("C:/Users/x/proj")) == "/run/desktop/mnt/host/c/Users/x/proj"
    else:
        assert docker_host_path(Path("/home/x/proj")) == "/home/x/proj"
