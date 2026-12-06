#!/bin/bash
# Verifier: run the new feature tests and the existing regression suite, then compute the reward.
set -uo pipefail
mkdir -p /logs/verifier
echo 0 > /logs/verifier/reward.txt        # never trust a reward file written during the agent run
cd /app
cp /tests/test_task.py /app/test_task.py
python -m pytest -rA -q -p no:cacheprovider --tb=short tests test_task.py > /logs/verifier/pytest.log 2>&1
python /tests/compute_reward.py /logs/verifier/pytest.log /tests/fail_to_pass.json /tests/pass_to_pass.json /logs/verifier/reward.txt
