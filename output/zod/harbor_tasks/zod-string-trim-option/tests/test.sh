#!/bin/bash
# Verifier: build (if needed), run the new feature tests and the existing regression suite, compute the reward.
set -uo pipefail
mkdir -p /logs/verifier
echo 0 > /logs/verifier/reward.txt        # never trust a reward file written during the agent run
cd /app
( true ) || echo "build failed (see build.log)"
mkdir -p /logs/verifier; cp /tests/task-feature.test.ts /app/packages/zod/src/v4/classic/tests/task-feature.test.ts
cd /app && pnpm vitest run --project zod --reporter=json --outputFile=/logs/verifier/suite_raw.json > /logs/verifier/suite.log 2>&1
python3 /tests/poly_reward.py parse vitest /logs/verifier/suite_raw.json /logs/verifier/suite.json --root /app
cd /app
python3 /tests/poly_reward.py reward /tests/fail_to_pass.json /tests/pass_to_pass.json /logs/verifier/reward.txt \
  /logs/verifier/suite.json
