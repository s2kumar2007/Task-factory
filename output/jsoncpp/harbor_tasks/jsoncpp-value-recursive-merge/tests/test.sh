#!/bin/bash
# Verifier: build (if needed), run the new feature tests and the existing regression suite, compute the reward.
set -uo pipefail
mkdir -p /logs/verifier
echo 0 > /logs/verifier/reward.txt        # never trust a reward file written during the agent run
cd /app
( cd /app && cmake --build build -j4 > /logs/verifier/build.log 2>&1 ) || echo "build failed (see build.log)"
mkdir -p /logs/verifier
if g++ -std=c++17 -O0 -I/app/include -I/tests /tests/feature_test.cpp /app/build/lib/libjsoncpp.a -o /tmp/feature_test > /logs/verifier/feature_compile.log 2>&1; then
  timeout 120 /tmp/feature_test > /logs/verifier/feature.log 2>&1
else
  echo "feature test did not compile (see feature_compile.log)" > /logs/verifier/feature.log
fi
python3 /tests/poly_reward.py parse harness /logs/verifier/feature.log /logs/verifier/feature.json
mkdir -p /logs/verifier; cd /app/build
ctest --output-junit /logs/verifier/ctest.xml > /logs/verifier/ctest.log 2>&1
python3 /tests/poly_reward.py parse junit /logs/verifier/ctest.xml /logs/verifier/ctest.json
: > /logs/verifier/units.log
for t in $(./bin/jsoncpp_test --list-tests); do
  if timeout 60 ./bin/jsoncpp_test --test "$t" > /tmp/unit.log 2>&1; then echo "JSONTEST PASSED $t" >> /logs/verifier/units.log
  else echo "JSONTEST FAILED $t" >> /logs/verifier/units.log; tail -20 /tmp/unit.log >> /logs/verifier/units.log; fi
done
python3 /tests/poly_reward.py parse jsontest /logs/verifier/units.log /logs/verifier/units.json
cd /app
python3 /tests/poly_reward.py reward /tests/fail_to_pass.json /tests/pass_to_pass.json /logs/verifier/reward.txt \
  /logs/verifier/feature.json /logs/verifier/ctest.json /logs/verifier/units.json
