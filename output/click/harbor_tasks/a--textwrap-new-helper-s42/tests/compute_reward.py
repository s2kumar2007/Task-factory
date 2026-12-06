#!/usr/bin/env python3
"""Harbor verifier reward for a feature task (standard library only; copied into tests/ of each task).

Usage: compute_reward.py <pytest -rA log> <fail_to_pass.json> <pass_to_pass.json> <reward.txt>

Reward rules (Innodata Track 1 / Harbor):
  * any PASS_TO_PASS (existing regression) test not passing  -> 0.0
  * otherwise                                                -> share of FAIL_TO_PASS (feature) tests passing
A missing test counts as not passing.
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Dict, List

_LINE = re.compile(r"^(PASSED|FAILED|ERROR|XFAIL|XPASS) (.+)$")


def parse_pytest_ra(text: str) -> Dict[str, str]:
    """Map pytest node id -> outcome from the short summary printed by `pytest -rA`."""
    outcomes: Dict[str, str] = {}
    for raw in text.splitlines():
        m = _LINE.match(raw.rstrip())
        if not m:
            continue
        status, rest = m.group(1), m.group(2)
        node = rest if status == "PASSED" else rest.split(" - ", 1)[0]
        node = node.strip()
        if "::" not in node:  # collection errors are reported per file
            node = node.split(" ", 1)[0]
        prev = outcomes.get(node)
        # a test that errored in teardown after passing is not a pass
        if prev is None or status in ("FAILED", "ERROR"):
            outcomes[node] = status.lower()
    return outcomes


def compute_reward(outcomes: Dict[str, str], fail_to_pass: List[str], pass_to_pass: List[str]) -> Dict[str, object]:
    broken = [t for t in pass_to_pass if outcomes.get(t) != "passed"]
    passed_feature = [t for t in fail_to_pass if outcomes.get(t) == "passed"]
    if broken:
        reward = 0.0
    elif not fail_to_pass:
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
    }


def main(argv: List[str]) -> int:
    log, f2p, p2p, out = (Path(a) for a in argv[1:5])
    text = log.read_text(encoding="utf-8", errors="replace") if log.exists() else ""
    result = compute_reward(
        parse_pytest_ra(text),
        json.loads(f2p.read_text(encoding="utf-8")),
        json.loads(p2p.read_text(encoding="utf-8")),
    )
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(f"{result['reward']}\n", encoding="utf-8")
    (out.parent / "reward_details.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
