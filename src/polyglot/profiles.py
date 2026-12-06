"""Language profiles: everything the factory needs to know about building and testing one kind of repository.

A profile describes, for its language and test runner:
  * the environment Dockerfile (the repository at the recorded commit, built with its own toolchain);
  * where the generated feature test goes and how it is run;
  * how the existing regression suite is run;
  * how every runner's native report is normalised into {test_id: status} (src/harbor_assets/poly_reward.py);
  * what source files the LLM may read and edit, and the rules for writing tests in that language.

Shell snippets use two placeholders: {T} = folder holding the task's test assets (/tests under Harbor, /work during
validation) and {L} = folder for logs and normalised outcome files.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Dict, List, Sequence


@dataclass
class Profile:
    key: str                          # short name used on the CLI and in output paths
    owner_name: str                   # owner/name on GitHub
    url: str
    ref: str                          # release tag (resolved to the full 40-char commit)
    language: str
    test_runner: str
    license: str
    feature_file: str                 # name of the generated test file inside tests/
    feature_prefix: str               # normalised id prefix of feature tests
    source_globs: Sequence[str]       # files shown to the model (ideation outline + implementation context)
    forbidden_parts: Sequence[str]    # path segments the solution may not touch
    allow_new_files: bool
    example_tests: Sequence[str]      # existing test files whose style the model should copy
    test_rules: str
    memory_mb: int = 4096
    cpus: int = 2
    extra_assets: Sequence[str] = field(default_factory=tuple)
    dockerfile: Callable[["Profile", str], str] = None            # type: ignore[assignment]
    build_sh: str = ""                # rebuild after a patch; non-zero exit = build failure
    feature_sh: str = ""              # run only the feature test -> {L}/feature.json
    suite_sh: str = ""                # feature test + full regression suite -> {L}/*.json (outcome maps)
    suite_outputs: Sequence[str] = ()  # outcome files suite_sh writes (relative to {L})
    regression_sh: str = ""           # regression suite only (baseline) -> {L}/*.json
    regression_outputs: Sequence[str] = ()
    log_files: Sequence[str] = ()     # logs worth showing the model after a failure (relative to {L})

    def fmt(self, snippet: str, tests_dir: str, logs_dir: str) -> str:
        return snippet.replace("{T}", tests_dir).replace("{L}", logs_dir)

    def is_forbidden(self, path: str) -> bool:
        parts = path.replace("\\", "/").split("/")
        return any(p in self.forbidden_parts for p in parts) or bool(re.search(r"\.(test|spec)\.[jt]sx?$", path))

    def source_files(self, repo: Path) -> List[str]:
        out: List[str] = []
        for g in self.source_globs:
            for p in sorted(Path(repo).glob(g)):
                rel = p.relative_to(repo).as_posix()
                if p.is_file() and not self.is_forbidden(rel) and rel not in out:
                    out.append(rel)
        return out


# ----------------------------------------------------------------------------- colinhacks/zod (TypeScript, vitest)
def _zod_dockerfile(p: Profile, commit: str) -> str:
    return f"""# {p.owner_name} at commit {commit} (unmodified): pnpm install && pnpm build, tests with vitest.
FROM node:22-bookworm-slim
RUN apt-get update && apt-get install -y --no-install-recommends git ca-certificates python3 \\
 && rm -rf /var/lib/apt/lists/*
RUN npm install -g pnpm@10.12.1
ENV CI=1
WORKDIR /app
RUN git init -q . \\
 && git remote add origin {p.url}.git \\
 && git fetch -q --depth 1 origin {commit} \\
 && git checkout -q FETCH_HEAD \\
 && test "$(git rev-parse HEAD)" = "{commit}"
RUN pnpm install --frozen-lockfile
RUN pnpm build
"""


ZOD_FEATURE_PATH = "packages/zod/src/v4/classic/tests/task-feature.test.ts"
_ZOD_VITEST = "pnpm vitest run --project zod"

ZOD = Profile(
    key="zod",
    owner_name="colinhacks/zod",
    url="https://github.com/colinhacks/zod",
    ref="v4.5.4",            # newest release that still builds with pnpm (v4.6.x switched to the "nub" package manager)
    language="TypeScript",
    test_runner="vitest",
    license="MIT",
    feature_file="task-feature.test.ts",
    feature_prefix=ZOD_FEATURE_PATH + " > ",
    source_globs=("packages/zod/src/v4/core/*.ts", "packages/zod/src/v4/classic/*.ts", "packages/zod/src/v4/mini/*.ts"),
    forbidden_parts=("tests", "node_modules", "locales", "v3"),
    allow_new_files=True,
    example_tests=("packages/zod/src/v4/classic/tests/string.test.ts", "packages/zod/src/v4/classic/tests/object.test.ts"),
    test_rules="""Feature tests are ONE vitest file (TypeScript) placed at packages/zod/src/v4/classic/tests/task-feature.test.ts.
- Start with: import { describe, expect, test } from "vitest"; and import * as z from "zod/v4"; (you may also import from "zod/v4/core" or "zod/v4/mini" when the feature lives there).
- Write 4 to 10 test(...) cases with unique, descriptive names. Every test must be deterministic (no time, randomness, network, filesystem).
- Never call console.* (the suite fails any test that logs). Do not use snapshots (toMatchSnapshot / toMatchInlineSnapshot).
- The file is type-checked with tsc: it must compile once the feature exists. Use only API that the instruction documents.
- Test observable behaviour through the public API (parse / safeParse results, error issues and messages, returned values).""",
    memory_mb=6144,
    cpus=2,
    dockerfile=_zod_dockerfile,
    build_sh="true",
    feature_sh=f"""mkdir -p {{L}}; cp {{T}}/task-feature.test.ts /app/{ZOD_FEATURE_PATH}
cd /app && {_ZOD_VITEST} {ZOD_FEATURE_PATH} --reporter=json --outputFile={{L}}/feature_raw.json > {{L}}/feature.log 2>&1
python3 {{T}}/poly_reward.py parse vitest {{L}}/feature_raw.json {{L}}/feature.json --root /app""",
    suite_sh=f"""mkdir -p {{L}}; cp {{T}}/task-feature.test.ts /app/{ZOD_FEATURE_PATH}
cd /app && {_ZOD_VITEST} --reporter=json --outputFile={{L}}/suite_raw.json > {{L}}/suite.log 2>&1
python3 {{T}}/poly_reward.py parse vitest {{L}}/suite_raw.json {{L}}/suite.json --root /app""",
    suite_outputs=("suite.json",),
    regression_sh=f"""mkdir -p {{L}}; cd /app && {_ZOD_VITEST} --reporter=json --outputFile={{L}}/suite_raw.json > {{L}}/suite.log 2>&1
python3 {{T}}/poly_reward.py parse vitest {{L}}/suite_raw.json {{L}}/suite.json --root /app""",
    regression_outputs=("suite.json",),
    log_files=("feature.log", "suite.log"),
)


# ----------------------------------------------------------------------------- open-source-parsers/jsoncpp (C++, CMake + ctest)
def _jsoncpp_dockerfile(p: Profile, commit: str) -> str:
    return f"""# {p.owner_name} at commit {commit} (unmodified): CMake build, tests with ctest.
FROM gcc:13-bookworm
RUN apt-get update && apt-get install -y --no-install-recommends cmake python3 git ca-certificates \\
 && rm -rf /var/lib/apt/lists/*
WORKDIR /app
RUN git init -q . \\
 && git remote add origin {p.url}.git \\
 && git fetch -q --depth 1 origin {commit} \\
 && git checkout -q FETCH_HEAD \\
 && test "$(git rev-parse HEAD)" = "{commit}"
RUN cmake -S . -B build -DCMAKE_BUILD_TYPE=Release -DJSONCPP_WITH_POST_BUILD_UNITTEST=OFF \\
      -DBUILD_STATIC_LIBS=ON -DBUILD_SHARED_LIBS=OFF -DBUILD_OBJECT_LIBS=OFF \\
 && cmake --build build -j4
"""


_CPP_FEATURE = """mkdir -p {L}
if g++ -std=c++17 -O0 -I/app/include -I{T} {T}/feature_test.cpp /app/build/lib/libjsoncpp.a -o /tmp/feature_test > {L}/feature_compile.log 2>&1; then
  timeout 120 /tmp/feature_test > {L}/feature.log 2>&1
else
  echo "feature test did not compile (see feature_compile.log)" > {L}/feature.log
fi
python3 {T}/poly_reward.py parse harness {L}/feature.log {L}/feature.json"""

_CPP_REGRESSION = """mkdir -p {L}; cd /app/build
ctest --output-junit {L}/ctest.xml > {L}/ctest.log 2>&1
python3 {T}/poly_reward.py parse junit {L}/ctest.xml {L}/ctest.json
: > {L}/units.log
for t in $(./bin/jsoncpp_test --list-tests); do
  if timeout 60 ./bin/jsoncpp_test --test "$t" > /tmp/unit.log 2>&1; then echo "JSONTEST PASSED $t" >> {L}/units.log
  else echo "JSONTEST FAILED $t" >> {L}/units.log; tail -20 /tmp/unit.log >> {L}/units.log; fi
done
python3 {T}/poly_reward.py parse jsontest {L}/units.log {L}/units.json"""

JSONCPP = Profile(
    key="jsoncpp",
    owner_name="open-source-parsers/jsoncpp",
    url="https://github.com/open-source-parsers/jsoncpp",
    ref="1.9.8",
    language="C++",
    test_runner="CMake + ctest",
    license="MIT (or Public Domain where recognised)",
    feature_file="feature_test.cpp",
    feature_prefix="feature::",
    source_globs=("include/json/*.h", "src/lib_json/*.cpp", "src/lib_json/*.h", "src/lib_json/*.inl"),
    forbidden_parts=("test", "test_lib_json", "build", "devtools"),
    allow_new_files=False,
    example_tests=("src/test_lib_json/main.cpp",),
    extra_assets=("task_harness.h",),
    test_rules="""Feature tests are ONE C++17 file named feature_test.cpp, compiled as
  g++ -std=c++17 -I/app/include -I<tests dir> feature_test.cpp libjsoncpp.a
- Start with: #include "task_harness.h" and #include <json/json.h> (plus standard headers you need).
- task_harness.h provides main(): do NOT write main(). Declare tests with TASK_TEST(snake_case_name) { ... } and assert with
  CHECK(cond), CHECK_EQ(actual, expected), CHECK_THROWS(stmt), CHECK_NOTHROW(stmt). CHECK_EQ prints both values with
  operator<<, so compare std::string / numbers / bool (not Json::Value directly; compare value.asString(), toStyledString(), etc.).
- Write 4 to 10 TASK_TEST cases with unique names. Deterministic only: no files, network, time or randomness.
- Use only the jsoncpp public API (include/json/*.h) as it exists after the feature is implemented, as documented in the instruction.""",
    memory_mb=4096,
    cpus=2,
    dockerfile=_jsoncpp_dockerfile,
    build_sh="cd /app && cmake --build build -j4 > {L}/build.log 2>&1",
    feature_sh=_CPP_FEATURE,
    suite_sh=_CPP_FEATURE + "\n" + _CPP_REGRESSION,
    suite_outputs=("feature.json", "ctest.json", "units.json"),
    regression_sh=_CPP_REGRESSION,
    regression_outputs=("ctest.json", "units.json"),
    log_files=("build.log", "feature_compile.log", "feature.log", "ctest.log", "units.log"),
)

PROFILES: Dict[str, Profile] = {p.key: p for p in (ZOD, JSONCPP)}


def get_profile(key: str) -> Profile:
    k = key.lower().split("/")[-1]
    if k not in PROFILES:
        raise KeyError(f"no language profile for '{key}' (available: {', '.join(PROFILES)}; click uses the Python pipeline)")
    return PROFILES[k]
