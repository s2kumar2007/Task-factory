#!/usr/bin/env python3
"""Test-result normaliser and Harbor reward for non-Python task packages (standard library only).

Copied into tests/ of every TypeScript (vitest) and C++ (CMake/ctest) task. Each test runner's native report is
converted into one JSON map {test_id: "passed" | "failed" | "skipped"}; the reward is then computed from those maps.

  poly_reward.py parse vitest   <vitest --reporter=json file> <out.json> [--root DIR]
  poly_reward.py parse harness  <feature test stdout>         <out.json>   (lines: TASK_RESULT PASSED|FAILED <name>)
  poly_reward.py parse jsontest <unit loop stdout>            <out.json>   (lines: JSONTEST PASSED|FAILED <name>)
  poly_reward.py parse junit    <ctest --output-junit file>   <out.json> [--prefix P]
  poly_reward.py reward <fail_to_pass.json> <pass_to_pass.json> <reward.txt> <outcomes.json> [<outcomes.json> ...]

Reward rules (Innodata Track 1 / Harbor):
  * any PASS_TO_PASS (existing regression) test not passing  -> 0.0
  * otherwise                                                -> share of FAIL_TO_PASS (feature) tests passing
A missing test (e.g. the feature test file did not compile) counts as not passing.
"""
from __future__ import annotations

import json
import os
import re
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Dict, List

RANK = {"failed": 3, "skipped": 2, "passed": 1}


def _merge(out: Dict[str, str], key: str, status: str) -> None:
    prev = out.get(key)
    if prev is None or RANK.get(status, 3) > RANK.get(prev, 3):
        out[key] = status


def parse_vitest(path: Path, root: str = "/app") -> Dict[str, str]:
    """vitest JSON reporter -> {"<file relative to root> > <full test name>": status}.
    A test file that failed to load (syntax/type/import error) is reported as "<file> > <file load>": failed."""
    out: Dict[str, str] = {}
    try:
        data = json.loads(path.read_text(encoding="utf-8", errors="replace"))
    except (OSError, ValueError):
        return out
    for res in data.get("testResults", []) or []:
        name = str(res.get("name", ""))
        rel = os.path.relpath(name, root).replace("\\", "/") if name.startswith("/") else name
        assertions = res.get("assertionResults", []) or []
        for a in assertions:
            st = str(a.get("status", "failed"))
            status = "passed" if st == "passed" else ("skipped" if st in ("pending", "skipped", "todo", "disabled") else "failed")
            full = str(a.get("fullName") or a.get("title") or "")
            _merge(out, f"{rel} > {full}", status)
        if res.get("status") == "failed" and not assertions:
            _merge(out, f"{rel} > <file load>", "failed")
    return out


_HARNESS = re.compile(r"^TASK_RESULT (PASSED|FAILED) (\S.*)$")
_JSONTEST = re.compile(r"^JSONTEST (PASSED|FAILED) (\S.*)$")


def _parse_lines(path: Path, pattern: "re.Pattern[str]", prefix: str) -> Dict[str, str]:
    out: Dict[str, str] = {}
    text = path.read_text(encoding="utf-8", errors="replace") if path.exists() else ""
    for line in text.splitlines():
        m = pattern.match(line.strip())
        if m:
            _merge(out, prefix + m.group(2).strip(), "passed" if m.group(1) == "PASSED" else "failed")
    return out


def parse_junit(path: Path, prefix: str = "ctest::") -> Dict[str, str]:
    out: Dict[str, str] = {}
    try:
        tree = ET.parse(str(path))
    except (OSError, ET.ParseError):
        return out
    for case in tree.iter("testcase"):
        name = case.get("name", "")
        status = "passed"
        if case.find("failure") is not None or case.find("error") is not None:
            status = "failed"
        elif case.find("skipped") is not None or case.get("status") in ("notrun", "disabled"):
            status = "skipped"
        _merge(out, prefix + name, status)
    return out


def compute_reward(outcomes: Dict[str, str], fail_to_pass: List[str], pass_to_pass: List[str]) -> Dict[str, object]:
    broken = [t for t in pass_to_pass if outcomes.get(t) != "passed"]
    passed_feature = [t for t in fail_to_pass if outcomes.get(t) == "passed"]
    if broken or not fail_to_pass:
        reward = 0.0
    else:
        reward = len(passed_feature) / len(fail_to_pass)
    return {
        "reward": round(reward, 4),
        "feature_passed": len(passed_feature),
        "feature_total": len(fail_to_pass),
        "regression_broken": len(broken),
        "regression_total": len(pass_to_pass),
        "regression_broken_examples": broken[:20],
        "feature_failed_examples": [t for t in fail_to_pass if outcomes.get(t) != "passed"][:20],
    }


def _opt(argv: List[str], name: str, default: str) -> str:
    return argv[argv.index(name) + 1] if name in argv and argv.index(name) + 1 < len(argv) else default


def main(argv: List[str]) -> int:
    if len(argv) < 2:
        print(__doc__)
        return 2
    if argv[1] == "parse":
        fmt, src, dst = argv[2], Path(argv[3]), Path(argv[4])
        if fmt == "vitest":
            res = parse_vitest(src, _opt(argv, "--root", "/app"))
        elif fmt == "harness":
            res = _parse_lines(src, _HARNESS, _opt(argv, "--prefix", "feature::"))
        elif fmt == "jsontest":
            res = _parse_lines(src, _JSONTEST, _opt(argv, "--prefix", "jsontest::"))
        elif fmt == "junit":
            res = parse_junit(src, _opt(argv, "--prefix", "ctest::"))
        else:
            print(f"unknown format {fmt}")
            return 2
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_text(json.dumps(res, indent=1, sort_keys=True), encoding="utf-8")
        print(f"{fmt}: {sum(1 for s in res.values() if s == 'passed')} passed / {len(res)} tests -> {dst}")
        return 0
    if argv[1] == "reward":
        f2p = json.loads(Path(argv[2]).read_text(encoding="utf-8"))
        p2p = json.loads(Path(argv[3]).read_text(encoding="utf-8"))
        out = Path(argv[4])
        outcomes: Dict[str, str] = {}
        for p in argv[5:]:
            try:
                for k, v in json.loads(Path(p).read_text(encoding="utf-8")).items():
                    _merge(outcomes, k, v)
            except (OSError, ValueError):
                pass
        result = compute_reward(outcomes, f2p, p2p)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(f"{result['reward']}\n", encoding="utf-8")
        (out.parent / "reward_details.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
        print(json.dumps(result))
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
