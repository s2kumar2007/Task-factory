"""Unit tests for the multi-language factory (no Docker, no LLM)."""
import json
import subprocess
import sys
from pathlib import Path

from src.harbor_assets import poly_reward as pr
from src.polyglot import factory as F
from src.polyglot.profiles import JSONCPP, ZOD, get_profile

PATCH = """diff --git a/src/lib.cpp b/src/lib.cpp
--- a/src/lib.cpp
+++ b/src/lib.cpp
@@ -1,3 +1,6 @@
 int a() { return 1; }
+bool isSmall(int x) {
+  return x < 10 && x >= 0;
+}
 int b() { return 2; }
"""


def test_parse_vitest(tmp_path):
    raw = {"testResults": [
        {"name": "/app/pkg/a.test.ts", "status": "passed",
         "assertionResults": [{"fullName": "group works", "status": "passed"}, {"fullName": "todo", "status": "pending"}]},
        {"name": "/app/pkg/b.test.ts", "status": "failed", "assertionResults": [], "message": "SyntaxError"},
    ]}
    f = tmp_path / "r.json"
    f.write_text(json.dumps(raw))
    out = pr.parse_vitest(f, "/app")
    assert out == {"pkg/a.test.ts > group works": "passed", "pkg/a.test.ts > todo": "skipped",
                   "pkg/b.test.ts > <file load>": "failed"}


def test_parse_harness_and_junit(tmp_path):
    log = tmp_path / "f.log"
    log.write_text("TASK_RESULT PASSED one\nnoise\nTASK_RESULT FAILED two\n  x.cpp:3: CHECK failed\n")
    assert pr._parse_lines(log, pr._HARNESS, "feature::") == {"feature::one": "passed", "feature::two": "failed"}
    xml = tmp_path / "c.xml"
    xml.write_text('<testsuite><testcase name="ok"/><testcase name="bad"><failure message="x"/></testcase></testsuite>')
    assert pr.parse_junit(xml) == {"ctest::ok": "passed", "ctest::bad": "failed"}


def test_reward_rules():
    out = {"f1": "passed", "f2": "failed", "r1": "passed"}
    assert pr.compute_reward(out, ["f1", "f2"], ["r1"])["reward"] == 0.5
    assert pr.compute_reward(out, ["f1"], ["r1", "r2"])["reward"] == 0.0      # missing regression test -> 0
    assert pr.compute_reward(out, [], ["r1"])["reward"] == 0.0
    assert pr.compute_reward({"f1": "passed"}, ["f1"], [])["reward"] == 1.0


def test_reward_cli(tmp_path):
    (tmp_path / "f2p.json").write_text('["feature::a"]')
    (tmp_path / "p2p.json").write_text('["ctest::x"]')
    (tmp_path / "o1.json").write_text('{"feature::a": "passed"}')
    (tmp_path / "o2.json").write_text('{"ctest::x": "passed"}')
    script = Path(pr.__file__)
    subprocess.run([sys.executable, str(script), "reward", str(tmp_path / "f2p.json"), str(tmp_path / "p2p.json"),
                    str(tmp_path / "reward.txt"), str(tmp_path / "o1.json"), str(tmp_path / "o2.json")], check=True,
                   capture_output=True)
    assert (tmp_path / "reward.txt").read_text().strip() == "1.0"


def test_mutants_keep_diff_shape():
    muts = F.make_mutants(PATCH, 5, seed=1)
    assert muts and len({m["id"] for m in muts}) == len(muts)
    for m in muts:
        assert m["patch"] != PATCH
        assert len(m["patch"].splitlines()) == len(PATCH.splitlines())   # hunk line counts stay valid
        changed = [a for a, b in zip(m["patch"].splitlines(), PATCH.splitlines()) if a != b]
        assert len(changed) == 1 and changed[0].startswith("+")


def test_profiles_guard_paths():
    assert ZOD.is_forbidden("packages/zod/src/v4/classic/tests/x.test.ts")
    assert ZOD.is_forbidden("packages/zod/src/v4/classic/foo.spec.ts")
    assert not ZOD.is_forbidden("packages/zod/src/v4/core/schemas.ts")
    assert JSONCPP.is_forbidden("src/test_lib_json/main.cpp")
    assert not JSONCPP.is_forbidden("src/lib_json/json_value.cpp")
    assert get_profile("open-source-parsers/jsoncpp") is JSONCPP


def test_harbor_files_reference_assets():
    for p in (ZOD, JSONCPP):
        sh = F.harbor_test_sh(p)
        assert "/tests/poly_reward.py reward /tests/fail_to_pass.json /tests/pass_to_pass.json" in sh
        assert "{T}" not in sh and "{L}" not in sh
        df = p.dockerfile(p, "a" * 40)
        assert 'test "$(git rev-parse HEAD)" = "' + "a" * 40 in df
    toml = F.harbor_task_toml("t", JSONCPP, "b" * 40, {
        "title": "x", "category": "new-api", "difficulty": "easy", "target_files": ["a.h"], "fail_to_pass_count": 3,
        "pass_to_pass_count": 9, "mutation_score": 0.5, "provider": "gemini", "model": "m"}, "org")
    import tomllib
    data = tomllib.loads(toml)
    assert data["base_commit"] == "b" * 40 and data["metadata"]["language"] == "C++"


def test_difficulty_scale():
    assert F.difficulty(PATCH, 3) == "easy"
    big = PATCH + "".join(f"+line {i}\n" for i in range(200))
    assert F.difficulty(big, 8) == "hard"
