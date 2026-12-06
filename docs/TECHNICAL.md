# Technical explanation: Coding Task Factory (Innodata AI Hackathon, Track 1)

This document covers the design decisions, core assumptions, reused components, model choices and task-variation
strategy behind the factory. The factory reads one of the three allowed repositories at a release commit and produces
feature-development tasks as Harbor 0.25 packages, each validated with the `nop` (expect 0.0) and `oracle` (expect 1.0)
agents.

## 1. Repositories and starting commits

| Repository | Language / runner | Release tag | `base_commit` (full hash) | Existing tests at base |
|---|---|---|---|---|
| pallets/click | Python / pytest | 8.3.3 | `c06d2d0a6aee6bcc50bd8257be2a4a592f4e75d0` | 1,436 pass |
| colinhacks/zod | TypeScript / vitest (pnpm) | v4.5.4 | `e8e206fa33ac5fe7ce20a2beb12d57b1cb3df653` | ~5,170 pass (run twice; flaky ones excluded) |
| open-source-parsers/jsoncpp | C++ / CMake + ctest | 1.9.8 | `8519b8381f3c741ad1421f88237b1deda0b11412` | 130 pass (3 ctest entries + 127 unit cases) |

Why these tags:
* **zod v4.5.4** is the newest zod release that still uses pnpm. From v4.6.0 on, the repository's `packageManager` is
  `nub`, and its `pnpm-lock.yaml` no longer matches `package.json`: `pnpm install --frozen-lockfile` fails with
  `ERR_PNPM_LOCKFILE_MISSING_DEPENDENCY`. The participant guide prescribes `pnpm install && pnpm build` + `vitest`, so
  the environment uses pnpm 10.12.1 (the version pinned by v4.5.4).
* **jsoncpp 1.9.8** is the latest release; `cmake` + `ctest` pass 3/3.
* **click 8.3.3** is the latest release; the whole pytest suite passes.

Every environment Dockerfile fetches exactly that commit and checks it with
`test "$(git rev-parse HEAD)" = "<40-char hash>"`, so a task can never start from a modified repository.

## 2. Pipeline

```
resolve tag -> environment image (Docker) -> baseline suite x2 -> LLM ideation -> per idea (parallel):
   LLM implement -> patch from exact edits -> Docker validation -> [repair with logs, up to 2x]
   -> upstream-novelty check -> mutation testing + flakiness re-run -> save + Harbor package
-> harbor run nop / oracle on every package -> results/factory_summary.json
```

* **Python (click):** the original pipeline (`src/pipeline.py`, `src/generator.py`, `src/validators.py`,
  `src/harbor_export.py`) with profile `config/hackathon.yaml`.
* **TypeScript (zod) and C++ (jsoncpp):** `src/polyglot/` adds a language profile per repository
  (`profiles.py`: Dockerfile, build step, feature-test placement, regression command, report normalisation, editable
  source globs, test-writing rules) and a language-neutral factory (`factory.py`).

### 2.1 Everything runs in Docker
All builds and tests run in the task's own environment image, the same Dockerfile that ships in
`environment/Dockerfile`. They run with `--network none` and a memory limit. Harbor itself runs in a small Linux
container (`docker/harbor-runner`, Harbor 0.25.0) that drives the host Docker daemon, because the native Harbor CLI
crashes on Windows.

### 2.2 Normalised test results
Each runner's native report becomes one `{test_id: status}` map (`src/harbor_assets/poly_reward.py`, standard library
only, copied into every package's `tests/`):
* vitest `--reporter=json` → `packages/zod/src/.../file.test.ts > <full test name>`;
* the C++ feature harness (`task_harness.h`, `TASK_TEST(name)`) → `feature::<name>`;
* `ctest --output-junit` → `ctest::<name>`; the jsoncpp unit runner, run one case at a time → `jsontest::<Fixture/case>`.

The reward rules are the guide's: any PASS_TO_PASS test not passing → 0.0; otherwise the share of FAIL_TO_PASS tests
passing. A missing test counts as failing; for example, a feature test file that does not compile against the base API.

### 2.3 Acceptance gates (per candidate, one fresh container)
1. The feature tests run on the **unmodified** base commit.
2. The reference patch applies (`git apply`) and the project builds.
3. **All** feature tests pass with the patch, and at least **3** of them failed before it. Those become `fail_to_pass.json`.
4. Every existing test that passed in **both** baseline runs still passes. Those become `pass_to_pass.json`.
5. Novelty: identifiers the patch introduces that do not exist at the base commit must also not exist on the
   repository's **latest upstream default branch**. This enforces "generated features must not exist upstream".
6. Flakiness: the feature tests are run again on the patched tree and must give the same all-green result.
7. Mutation testing: up to 6 mutants of the reference solution. Each mutant alters **one added line** (flipped
   comparison or boolean operator, `true`/`false`, `+`/`-`, an off-by-one literal, a negated return). A mutant is
   *killed* when the build fails or any FAIL_TO_PASS test fails. The score is stored in `metadata.json` and `task.toml`.

When a gate fails, the reason and the relevant log tail go back to the LLM: the patch-apply error, compiler output,
failing assertion messages, or the names and messages of the regression tests that broke. The LLM returns a full
corrected answer, for up to 2 repair rounds.

### 2.4 Harbor package (per task)
```
instruction.md            only file the agent sees
task.toml                 schema 1.4, base_commit (40 chars), repository, release tag, licence, language, runner,
                          category, difficulty, F2P/P2P counts, mutation score, generator model
environment/Dockerfile    repository at base_commit, built with its own toolchain (pip / pnpm / cmake)
solution/solve.sh         oracle: git apply solution.patch
solution/solution.patch
tests/test.sh             build -> feature tests + full regression suite -> poly_reward.py -> /logs/verifier/reward.txt
tests/<feature test>      test_task.py | task-feature.test.ts | feature_test.cpp (+ task_harness.h)
tests/fail_to_pass.json   SWE-bench style
tests/pass_to_pass.json
tests/poly_reward.py      (compute_reward.py for click)
```

## 3. Task-variation strategy
* **Ideation asks for spread on purpose.** One LLM call sees an outline of every editable source file and the public
  names it declares. It must propose 9 ideas across six categories (`new-api`, `new-option`, `behaviour-change`,
  `validation-rule`, `output-format`, `interaction`), use each category at most twice, and never touch the same
  function or method twice.
* **Filters.** Ideas whose target files do not exist are dropped, and so are near-duplicates (slug match, or more than
  0.72 text similarity of title + behaviour).
* **Selection cap.** At most two accepted tasks per category in the final five. If fewer than five survive, the
  factory asks for a fresh round of ideas, excluding anything similar to what it already has.
* **Variation is about behaviour, not wording.** Every idea specifies its own observable behaviour, edge cases and
  error handling, and the hidden tests check exactly that.

## 4. Models and tools (declared as the guide requires)
| Purpose | Tool / model |
|---|---|
| Ideation, instructions, reference patches, tests, repairs (zod, jsoncpp) | Google Gemini `gemini-3.5-flash` (REST API, temperature 0, JSON mode) |
| click tasks | Google Gemini `gemini-2.5-flash` (earlier run, see README) |
| Builds and test runs | Docker 29: `node:22-bookworm-slim` + pnpm 10.12.1 + vitest 4; `gcc:13-bookworm` + CMake + ctest; `python:3.12-slim` + pytest |
| Validation matrix | Harbor 0.25.0 (`nop`, `oracle` agents) |
| Pipeline | Python 3.11 (this repository), no ML frameworks |
| Coding assistant used to build the pipeline | Claude Code |

LLM replies are cached on disk (`.cache/llm/`, keyed by a hash of the prompt). A rerun is therefore deterministic and
needs no API calls for prompts it has already answered. Pass `--no-cache` to force fresh generations.

## 5. Assumptions and limitations
* Feature tests for zod live in `packages/zod/src/v4/classic/tests/task-feature.test.ts` and are type-checked by
  vitest/tsc, as all zod tests are. A test that uses API missing at the base commit therefore fails there (counts as
  failing).
* C++ feature tests are a standalone executable linked against the freshly built `libjsoncpp.a`. Adding them does not
  change jsoncpp's CMake files.
* PASS_TO_PASS uses only tests that passed in both baseline runs. One zod test was flaky in a baseline run and is
  excluded.
* Novelty is checked by identifier: a feature implemented upstream under a different name would not be detected.
* Mutation testing is line-level and regex-based. Some mutants are equivalent (no test can catch them), so a score
  below 1.0 does not always mean a weak test.
