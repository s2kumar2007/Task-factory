# coding-task-factory

**Innodata AI Hackathon, Challenge 01: Coding Task Factory.**
A reusable pipeline that turns an existing codebase into realistic, *validated* coding tasks: Python repositories through
the main pipeline, and TypeScript (zod) and C++ (jsoncpp) through the multi-language factory
(see [Multi-language factory](#multi-language-factory-zod-and-jsoncpp)).
Every task is a folder with `prompt.md` / `instruction.md` (requirements), `solution.patch` (reference solution), `test_task.py` (automated tests), `metadata.json`, and `task.toml` (SWE-bench-style metadata),
and every saved task has passed three hard validation gates plus flakiness, mutation and interface checks.
The project also benchmarks models on the tasks (Pass@1) and produces a static HTML report as evidence that the tasks are
**different** (diversity table), **reliable** (gates, flakiness, mutation score, failure analysis) and **repeatable** (seeded; two runs give identical output).

## Quick start without the terminal

1. **Windows:** double-click `start.bat` (or run `start.bat` from Explorer).
2. **Mac / Linux:** run `./start.sh`.
3. Your browser opens the **Streamlit web interface** (`dashboard/app.py`) — or launch it from CLI with `python main.py ui`.

*(Optional Docker UI: `docker compose up --build` using `Dockerfile.ui` and `docker-compose.yml`.)*

## Innodata Track 1 submission: pallets/click + Harbor

The submission profile `config/hackathon.yaml` applies the participant guide's rules:

| Rule (participant guide) | How the profile meets it |
|---|---|
| Use one of the listed repositories | `repo: https://github.com/pallets/click@8.3.3` (release tag; all 1,436 existing tests pass) |
| Feature development / behaviour change only; no bug-fix tasks | `generation.tracks: [A]`. Track B (bug injection) is disabled and the Harbor exporter refuses tasks with a modified starting repo |
| Start from an unmodified real commit; full 40-char hash | `base_commit = "c06d2d0a6aee6bcc50bd8257be2a4a592f4e75d0"` at the top of every `task.toml` and in `[metadata]` |
| 5 substantively different tasks | `n_per_track: 5`, distinct (module, category) slots, diversity filter; oversampling + top-up rounds until 5 are saved |
| Harbor 0.25 package layout | `instruction.md`, `task.toml`, `environment/Dockerfile`, `solution/solve.sh` + `solution.patch`, `tests/test.sh` + `test_task.py` + `fail_to_pass.json` + `pass_to_pass.json` + `compute_reward.py` |
| Reward: any regression → 0, else share of feature tests passing | `tests/compute_reward.py` (stdlib only) parses `pytest -rA` and writes `/logs/verifier/reward.txt` |
| `nop` must score 0.0, `oracle` must score 1.0 | `export-harbor --validate` runs `harbor run -p <task> -a nop|oracle -k 1 -o <out> --no-delete -y` for every package |
| Declare tools and models | see *Tools and models used* below |

```bash
# Harbor CLI: nothing to install by hand. With harbor.runner: auto, Windows runs Harbor 0.25.0 inside a Linux
# container (docker/harbor-runner, built on first use) that drives the host Docker daemon; on Linux/macOS a native
# `harbor` on PATH (pip install "harbor==0.25.*", Python 3.12+) is used if present.

python main.py --config config/hackathon.yaml generate --seed 42          # 5 validated click feature tasks
python main.py --config config/hackathon.yaml export-harbor --validate    # Harbor packages + nop/oracle matrix
python main.py --config config/hackathon.yaml eval                        # benchmark (Pass@1)
python main.py --config config/hackathon.yaml run-all --seed 42           # all of the above + report
```
Outputs go to `output/click/` (`tasks/`, `harbor_tasks/`, `results/harbor_validation.json`, `results/report.html`).
In the web UI, choose the **Hackathon · pallets/click@8.3.3** profile in the sidebar: the run then adds a *Harbor package* stage,
and *Results & Benchmark* shows the nop/oracle table with a `harbor_tasks.zip` download.

How a package is built: `fail_to_pass` = feature tests that fail on the base commit and pass with the reference patch;
`pass_to_pass` = every existing click test that passes before and after the patch. Both lists are computed by running the
tests in the task's own Docker image (`--network none`), not guessed.

**Submitted tasks** (`output/click/harbor_tasks/`, base commit `c06d2d0a6aee6bcc50bd8257be2a4a592f4e75d0`, 1,436 pass-to-pass tests each):

| Task | What the agent must build | Difficulty | fail-to-pass | nop | oracle |
|---|---|---|---|---|---|
| `a--textwrap-new-helper-s42` | public `wrap_text(text, width=70, **kwargs)` in `click/_textwrap.py` | hard | 1 | 0.0 | 1.0 |
| `a--utils-validation-s42` | `validate_sentinel()` + readable `Sentinel.__repr__` in `click/_utils.py` | medium | 2 | 0.0 | 1.0 |
| `a-globals-validation-s42` | `pop_context()` raises a clear `RuntimeError` on an empty context stack | easy | 1 | 0.0 | 1.0 |
| `a-utils-cross-module-feature-s42` | `_expand_args` tolerates OS errors during glob expansion | easy | 1 | 0.0 | 1.0 |
| `a-utils-new-helper-s42` | public `to_bool()` string/number → bool converter in `click.utils` | hard | 2 | 0.0 | 1.0 |

Generation funnel over all runs: 33 candidates → 7 passed every gate → 2 removed in manual review (a near-duplicate of
another task, and a non-portable Windows-only rewrite) → 5 submitted. Benchmark (Pass@1 on the 5 tasks):
`gemini-2.5-flash` 1.00, mock-strong 0.80, mock-medium 0.80, mock-weak 0.60 (mock models only exercise the harness).

**Tools and models used:** Python 3.11 pipeline (this repo); LLM `gemini-2.5-flash` (Google Gemini API) writes task
instructions, reference patches and tests, and repairs rejected candidates; pytest 9.0.2 (pinned from click's `uv.lock`);
Docker; Harbor 0.25.0 (`nop` / `oracle` agents) for validation; mutation testing via this repo's own AST mutator
(`src/mutator.py`); benchmark agents: mock models by default, any `provider:model` with `eval --models`.

Validation evidence is committed in `output/click/results/`: `harbor_validation.json` (5/5 valid, nop 0.0 / oracle 1.0,
Harbor 0.25.0 in Docker), `eval.json`, `generation_log.json`, `run_summary.json` and `report.html` with its charts.

## Multi-language factory: zod and jsoncpp

`python main.py factory` builds Harbor 0.25 task packages for the other two allowed repositories. Everything is built and
tested inside Docker, in each task's own environment image. Language profiles live in `src/polyglot/profiles.py`, the
pipeline in `src/polyglot/factory.py`.

| Repository | Language / tests | Release | Base commit |
|---|---|---|---|
| `colinhacks/zod` | TypeScript / vitest | `v4.5.4` | `e8e206fa33ac5fe7ce20a2beb12d57b1cb3df653` |
| `open-source-parsers/jsoncpp` | C++ / CMake + ctest | `1.9.8` | `8519b8381f3c741ad1421f88237b1deda0b11412` |

Pipeline per repository:

1. **resolve:** clone at the release tag and record the full 40-character commit.
2. **baseline:** build the environment image and run the existing suite twice. Tests that pass both times become `pass_to_pass` candidates.
3. **ideate:** the LLM reads an outline of the source tree and proposes distinct feature or behaviour-change ideas.
4. **implement:** for each idea, the LLM writes `instruction.md`, the reference solution (exact search/replace edits) and the tests.
5. **validate:** at least 3 feature tests must fail on the base commit and pass with the solution, and no stable existing test may break. Failure logs go back to the LLM (repair loop).
6. **novelty:** identifiers the solution introduces must not already exist upstream.
7. **mutation and flakiness:** broken variants of the solution must be caught by the feature tests, and a re-run must give the same result.
8. **export:** write the Harbor package, then run `harbor run` with `nop` (expect 0.0) and `oracle` (expect 1.0).

```bash
python main.py factory --repo zod,jsoncpp            # 5 tasks per repo (--n), Gemini with fallback providers
python main.py factory --repo jsoncpp --no-harbor    # skip the nop/oracle runs
python main.py factory --repo zod --fresh            # ignore the previous run's accepted tasks and discarded ideas
```

A rerun resumes by default: it reuses tasks the previous run accepted and skips ideas it already discarded (both read
from `output/<repo>/logs/factory.jsonl`). Use `--fresh` to start over. Outputs go to `output/<repo>/tasks/` and
`output/<repo>/harbor_tasks/`. Other options: `--ideas`, `--repairs`, `--workers`, `--mutants`, `--seed`, `--provider`,
`--model` and `--fallback`.

**jsoncpp** (130 existing tests, all stable; 9 ideas, 19 attempts): 5 tasks, all valid in Harbor (nop 0.0 / oracle 1.0).

| Task | What the agent must build | Difficulty | fail-to-pass |
|---|---|---|---|
| `jsoncpp-reader-max-string-length` | `CharReaderBuilder` setting that rejects over-long strings | easy | 3 |
| `jsoncpp-value-as-bool-string-coercion` | `Value::asBool()` reads `"true"`/`"false"` strings correctly instead of treating any non-empty string as true | easy | 3 |
| `jsoncpp-value-diff-tree` | method that computes the structural difference between two `Json::Value`s | medium | 5 |
| `jsoncpp-value-recursive-merge` | recursive merge of two JSON objects | medium | 6 |
| `jsoncpp-value-take-member` | `Value::take(key, default)` removes a member from an object and returns it | medium | 7 |

**zod** (5,130 existing tests, all stable; a run is still in progress): 3 tasks so far.

| Task | What the agent must build | Difficulty | fail-to-pass | Harbor |
|---|---|---|---|---|
| `zod-compact-error-formatting` | `compactError` helper next to `flattenError` / `formatError` / `treeifyError` | easy | 5 | valid |
| `zod-parse-abort-early-option` | option to stop object/array validation at the first issue | easy | 4 | valid |
| `zod-string-trim-option` | trim option on string schemas | easy | 7 | pending |

Models: `gemini-2.5-flash` wrote and repaired all jsoncpp and zod tasks (fallback providers were configured but not used).

## How a judge can verify in 3 commands

```bash
pytest -q                                     # full test suite (project + sample repo)
python main.py run-all --seed 42              # end-to-end mock run -> tasks/, results/report.html
python main.py demo                           # <60s live validation proof (base fail -> patch pass -> regression -> removed fail)
```
Or simply launch the web UI (`start.bat` / `./start.sh` / `python main.py ui`) and follow the steps: Repository Setup → Generate Tasks → Saved Tasks → Results & Benchmark.

## Architecture

```mermaid
flowchart LR
    R[(repos/sample-shop-api)] --> AN[Analyzer<br/>AST index + baseline pytest]
    AN -->|usable modules| GA[Track A generator<br/>feature / edge-case bundle]
    AN -->|usable modules| GB[Track B generator<br/>AST bug injection + bug report]
    LLM{{src/llm.py<br/>mock / Gemini / Groq / DeepSeek / NVIDIA}} --> GA
    LLM --> GB
    GA --> V
    GB --> V
    subgraph V[Validation, each step in a fresh sandbox copy]
      G1[Gate 1<br/>base fails by assertion] --> G2[Gate 2<br/>patch makes tests pass] --> G3[Gate 3<br/>existing tests pass]
      G3 --> X[Flakiness x3<br/>mutation score<br/>interface check]
    end
    V -->|gate failed| H[Healer<br/>max 2 attempts<br/>logs/repairs.jsonl]
    H -->|corrected bundle| V
    V -->|all checks pass| D{Diversity filter<br/>files+category / TF-IDF 0.8}
    D -->|new| B[(tasks/ bank)]
    B --> E[Evaluator<br/>prompt + relevant files only<br/>hidden tests + regression]
    E --> J[results/eval.json<br/>Pass@1]
    B --> RP[Report<br/>results/report.html]
    J --> RP
    SB[[Sandbox<br/>Docker: no network, 512 MB, 15 s, non-root<br/>fallback: temp dir + subprocess]] -.-> V
    SB -.-> E
```

| Folder / file | Purpose |
|---|---|
| `src/analyzer.py` | AST index (files, signatures, docstrings, imports); runs baseline pytest and excludes modules whose tests already fail |
| `src/generator.py` | Track A (LLM feature/edge-case bundles) and Track B (bug injection) generation, prompts, difficulty estimate |
| `src/mutator.py` | AST mutator: off-by-one, flipped comparison, swapped and/or, removed None check, wrong constant (+ arithmetic swap for scoring) |
| `src/sandbox.py` | Docker sandbox, local fallback, `git apply`, pytest runner |
| `src/validators.py` | Gates 1-3, flakiness, mutation score, interface check |
| `src/healer.py` | Repair loop (max 2 attempts, every attempt logged) |
| `src/bank.py` | Task bank and diversity filter |
| `src/pipeline.py` | generate -> validate -> repair -> filter -> save, funnel bookkeeping |
| `src/evaluator.py` | Model benchmark and Pass@1 |
| `src/report.py` | PNG charts and `results/report.html` |
| `src/llm.py`, `src/mock_library.py` | The single LLM wrapper, and the offline mock provider's canned answers |
| `src/schemas.py` | Pydantic models (strict validation of all LLM JSON) and settings |
| `repos/sample-shop-api/` | Sample source codebase: a small shop (cart, pricing, inventory, orders, users), 36 passing tests |
| `repos/text-utils/` | Second fixture repo (`src/` layout, `text_utils` package, 22 passing tests) proving repo-agnostic operation |

## Install

Requires Python 3.11+ (developed on 3.12) and git.

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

# Optional but recommended: the Docker sandbox (python:3.11-slim, non-root, --network none, --memory 512m, 15 s timeout)
docker build -t coding-task-factory-sandbox .
```

`config/settings.yaml` has `sandbox.mode: auto`: Docker is used when the daemon is running and the image exists, otherwise the pipeline
falls back to a temp directory plus subprocess (still a fresh copy per run, with a new network namespace via `unshare` and a 512 MB memory limit where the OS allows it).
Set `docker` to require Docker or `local` to force the fallback.

## One-command run

```bash
python main.py run-all --seed 42
```

This empties `tasks/`, `results/` and `logs/`, then generates 10 tasks per track, validates them (with repair), saves the survivors,
benchmarks three simulated models, writes `results/report.html` and prints a summary. It needs **no API keys** (default provider: `mock`).
It takes about two minutes on one CPU.

### Commands

```bash
python main.py analyze  --repo repos/sample-shop-api        # index + baseline tests (--repo overrides settings.yaml)
python main.py generate --track A|B|both --n 10 --seed 42   # generate, validate, repair, save to tasks/ (--repo, --no-cache)
python main.py validate --task tasks/<task_id>              # re-run all gates and checks on a saved task (--repo)
python main.py eval     --models mock-weak,mock-strong      # Pass@1 -> results/eval.json (--repo, --no-cache)
python main.py report                                       # charts + results/report.html (incl. failure analysis)
python main.py run-all  --seed 42                           # everything above in one go (--repo, --n, --no-cache)
python main.py demo     [--task <id>]                       # fast live validation proof (<60s, no LLM calls)
python main.py export-tasks --layout swebench --out exported/ # SWE-bench JSONL + folders
python main.py list-models --provider nvidia                # list models via GET /v1/models
python main.py check-hardcoding                             # verify src/ has no repo-specific strings outside mock_library.py
python main.py factory --repo zod,jsoncpp                   # multi-language Harbor tasks (Docker + real LLM; --fresh, --no-harbor)
pytest                                                      # project tests + the sample repo's own tests
```

## Web interface (`dashboard/app.py`)

A multi-page site with a top navigation bar, backed by `src/service.py` (the same functions used by the CLI).
The workflow is split into clear steps, each with a "continue" button to the next:

0. **Overview:** what the tool does, headline numbers for the current task bank (validated tasks, mutation score, best Pass@1) and the latest job.
1. **Repository Setup:** paste a GitHub URL or local path (+ optional branch/tag/SHA) or use a quick pick, then **Run preflight checks**. Each check (resolve/clone, size, Python files, tests, dependencies, baseline suite, usable modules) is shown as a pass/fail row.
2. **Generate Tasks:** choose tracks, tasks per track, Track B bug-injection mode, seed and "start fresh"; a summary card shows repo, preflight status, model and sandbox. Generation runs in a background thread with a live stage stepper (Preflight → Generate → Validate → Report), progress, ETA, live log and **Cancel**.
3. **Saved Tasks:** filter/search the bank and inspect any task (instruction, solution patch, injected bug, hidden tests, metadata) and run the 4-step **validation proof** live (base fails → patch passes → existing suite passes → reverse patch fails).
4. **Results & Benchmark:** validation funnel chart, "why candidates failed" table, Pass@1 benchmark for any model specs (mock or real), downloads (`report.html`, `tasks.zip`), SWE-bench JSONL export, publish to `docs/`, and a full report preview.

The sidebar holds the model provider (Mock for offline runs, or Gemini / Groq / DeepSeek / NVIDIA with an API key saved to the git-ignored `.env`), sandbox mode, validation depth (Fast: 2 flakiness runs, 3 mutants; Standard: 3 runs, 10 mutants) and environment status.
UI choices (provider, model, repo, sandbox, run options) are remembered across reloads in the git-ignored `.cache/ui_prefs.json`. Theme: `.streamlit/config.toml`.

### Run on any GitHub repository
Pass a GitHub/GitLab HTTPS URL (with optional `@<ref>` or `--ref <branch|tag|sha>`) to `--repo` or the Repository Setup page:
```bash
python main.py preflight --repo https://github.com/owner/repo@main
python main.py run-all  --repo https://github.com/owner/repo --n 10 --seed 42
```
Clones use `git clone --depth 1 -c core.hooksPath=/dev/null --no-recurse-submodules` into `workspace/<owner>__<name>/<commit>` (size-guarded by `repo_source.max_repo_mb`), and `preflight` installs repo dependencies into an isolated venv inside `workspace/venvs/`.

### Read-only hosted mode
Set `FACTORY_READ_ONLY=1` before starting Streamlit to hide the Repository Setup and Generate pages and all run/benchmark/publish buttons; Overview, **Saved Tasks** and **Results & Benchmark** stay browsable.

### Publish results with GitHub Pages
Run `python main.py publish-report` (or click **Publish static report** in the Report tab) to copy `docs/index.html`, charts, `docs/results.json`, `docs/.nojekyll`, and `docs/tasks/<id>/`. Then in GitHub: **Settings -> Pages -> Deploy from a branch -> `main` / `/docs`**.

### Safety notes
- Generated tests and patches always execute inside the sandbox (`Docker --network none` when available, otherwise temp dir + subprocess), never directly on your working repo.
- Sandboxed test runs get an empty stdin (`stdin=DEVNULL`), so a test that reads input fails fast instead of hanging the web UI's validation proof.
- Git clones disable hooks (`core.hooksPath=/dev/null`), disable submodule recursion, reject credentials in URLs, and enforce `repo_source.allowed_hosts` and `max_repo_mb`.
- Session API keys entered in the UI live only in `st.session_state` in memory and are scrubbed from job logs, cache, and reports. Hosting a public generator without authentication is not recommended.

## Live demo

Run `python main.py demo` (or `--task <id>`) to see Innodata's validation proof in under 60 seconds with no network calls:
1. Prints the task package files, instruction preview, patch headers, and test names.
2. Runs **Gate 1** on the base repo (fails with assertion failure), applies the reference patch for **Gate 2** (passes) and **Gate 3** (existing suite passes), then reverses the patch (`git apply -R`) and confirms the test fails again when the implementation is removed.
3. Prints the latest funnel, Pass@1 table, and path to `results/report.html`.

### Real-LLM readiness & repo-agnostic features

* **Full-file fallback (Track A):** LLMs are instructed to prefer `solution_files` (`{"<path>": "<complete new file>"}`) over raw unified diffs (`solution_patch`), and `src/generator.py` builds clean unified diffs via `make_diff` (rejecting paths outside the repo or inside `tests/`/`test/`). Both `solution_files` and `solution_patch` are accepted.
* **Multi-file tasks (Track A):** `cross-module-feature` and `refactor-with-behavior` automatically include related callers/callees from `RepoIndex` and allow multi-file `solution_files` edits (scored higher in `estimate_difficulty`).
* **LLM bug injector (Track B):** `generation.track_b_mode` (`ast` | `llm` | `mixed`, default `mixed`) supports AST mutations and LLM-injected single-function logic bugs (validated to parse, import cleanly, and modify only one function; `bug_origin` recorded in `metadata.json`, `task.toml`, and `report.html`). Mock provider falls back to `ast`.
* **Import-aware prompt context:** Track A prompts include directly imported repo modules and related existing test names, capped at `generation.max_prompt_chars` (default `24000`) while always keeping the target file in full.
* **Disk response cache:** `HTTPProvider` caches replies in `.cache/llm/` keyed by SHA-256 of `(provider, model, system, user, temperature)` (no API keys or headers are stored). Controlled by `llm.cache: true` in `config/settings.yaml`, `LLM_CACHE=0`, or `--no-cache`.
* **Measured difficulty & separated report sections:** `eval` computes `measured_difficulty` across evaluated real models (`0 solved = hard`, `all = easy`, else `medium`) and `report.html` separates **Mock provider results** from **Real model results** (showing `"No real-model run yet"` when none exist).
* **Run summary:** `results/run_summary.json` and `report.html` record per-provider/model LLM calls, cache hits/misses, prompt/completion tokens, optional `llm.price_per_1m_tokens` cost estimate, and wall-clock stage timings.
* **Export to SWE-bench JSONL & configurable layout:** `package_layout` in `config/settings.yaml` controls task filenames (`instruction.md`, `prompt.md`, `solution.patch`, `test_task.py`, `metadata.json`, `task.toml`, `bug.patch`), and `python main.py export-tasks --layout swebench --out exported/` exports `tasks.jsonl` with `FAIL_TO_PASS` and `PASS_TO_PASS` test IDs.
* **Repo-agnostic analyzer & CLI:** Supports `src/` and flat layouts, `tests/` or `test/` directories, and `--repo` on `analyze`, `generate`, `validate`, `eval`, `run-all`, `demo`, and `export-tasks`. Difficulty estimation uses the repo's discovered top-level `packages`.

### Provider setup

All calls go through `src/llm.py`. Provider and keys come from the environment (never from files in the repo):

| Provider | Env API key | Example `--models` spec / default model |
|---|---|---|
| `mock` | *(none)* | `mock` (offline deterministic library) |
| `gemini` | `GEMINI_API_KEY` | `gemini:gemini-2.5-flash` |
| `groq` | `GROQ_API_KEY` | `groq:llama-3.3-70b-versatile` |
| `deepseek` | `DEEPSEEK_API_KEY` | `deepseek:deepseek-chat` |
| `nvidia` | `NVIDIA_API_KEY` | `nvidia:nvidia/nemotron-3.5-lightning-30b-a3b` |

```bash
export LLM_PROVIDER=groq                   # mock | gemini | groq | deepseek | nvidia
export GROQ_API_KEY=...                    # or GEMINI_API_KEY / DEEPSEEK_API_KEY / NVIDIA_API_KEY
export LLM_MODEL=llama-3.3-70b-versatile   # optional (overrides default model)
python main.py list-models --provider nvidia
python main.py generate --track both --n 10 --seed 42
python main.py eval --models groq:llama-3.3-70b-versatile,nvidia:nvidia/nemotron-3.5-lightning-30b-a3b
```

The real-provider code paths are covered by unit tests with a fake HTTP transport; they could not be run against the live APIs in the environment this was built in.

## The two tracks

* **Track A (forward)**: the LLM receives the repo's signatures and one target file and returns a JSON bundle
  (`prompt_md`, `solution_patch` as a unified git diff, `test_code`). Task types: `new-helper`, `edge-case`, `validation`, `behavior-change`, `cross-module-feature`.
  The prompt must name exact functions, signatures, return values and error behaviour.
* **Track B (bug injection)**: an AST mutator injects one bug (off-by-one, flipped comparison, swapped and/or, removed None check, wrong constant) into a file.
  The buggy file is the starting state (`bug.patch`, applied before anything else), the original code is the reference solution, and the LLM writes a symptom-only bug report
  (no file, line or fix) and the test.

Each task folder:

```
tasks/<task_id>/
  prompt.md  instruction.md  solution.patch  test_task.py  metadata.json  task.toml
  bug.patch            (Track B only: creates the buggy starting state; solution.patch is relative to it)
```

`metadata.json` holds `task_id, repo, track, difficulty, category, target_files` and
`validation {gate_1_base_fail, gate_2_patch_pass, gate_3_regression_pass, repair_attempts_used, execution_time_sec, mutation_score, flaky_runs_identical, interface_check_passed}`.
`task.toml` holds SWE-bench-style metadata (`task_id`, `repo`, `base_commit`, `track`, `category`, `difficulty`, `target_files`, `seed`, and `[created_with]`).
`instruction.md` mirrors `prompt.md` (`validate` still supports older folders with `prompt.md` only).

## How validation works

| Step | Check | Rejects tasks where... |
|---|---|---|
| **Gate 1** | `test_task.py` run on the base repo | it **passes**, hits a collection/import/syntax error, times out, or fails with anything other than an assertion failure (`assert`, `AssertionError`, `pytest.fail`/`DID NOT RAISE`) |
| **Gate 2** | apply `solution.patch` with `git apply`, run `test_task.py` | the patch does not apply or the tests still fail |
| **Gate 3** | after the patch, run the repo's existing `tests/` | the reference solution breaks existing behaviour |
| Flakiness | Gate 2 repeated 3 times in fresh sandboxes | results (per-test outcomes) are not identical and green |
| Mutation score | about 10 seeded AST mutations of the code the solution adds/changes; score = killed / total | score < 0.5: the tests are too weak (surviving mutants are listed in the repair prompt) |
| Interface check | every *new* function/class/method/parameter/constant the tests use | the name is not specified in `prompt.md` (otherwise a solver cannot know it) |

Because a missing function normally makes a test fail with `ImportError`/`AttributeError`, generated tests are prefixed with three small helpers
(`require(obj, "name")`, `must_run(fn, ...)`, `expect_error(Exc, fn, ...)`) so that "not implemented yet" and "wrong exception" show up as assertion failures, which is what Gate 1 demands.

**Healer.** When any step fails, the failing gate and the pytest traceback or `git apply` error go back to the LLM for a corrected bundle (max 2 attempts, every attempt in `logs/repairs.jsonl`). Still failing: the task is discarded.

**Diversity filter.** A task is rejected if another saved task has the same target files and category, or if the TF-IDF cosine similarity of the prompt texts exceeds 0.8.

**Reproducibility.** Task ids are deterministic (`<track>-<module>-<type>-s<seed>`), all random choices use seeded RNGs, the mock provider is deterministic, and the sandbox pins `PYTHONHASHSEED`.
Running `python main.py run-all --seed 42` twice produced byte-identical task files, identical gate results (apart from wall-clock timings), the same funnel and an identical `results/eval.json`.

## Results (`python main.py run-all --seed 42`, **MOCK** provider)

> **MOCK provenance:** All numbers below were produced with `provider: mock` (`mock/mock`) and simulated benchmark models (`mock-weak`, `mock-medium`, `mock-strong`), not a real LLM. Real-LLM runs require setting `LLM_PROVIDER` and API keys.

Funnel (candidates that survive each stage, after repairs):

| generated | gate 1 | gate 2 | gate 3 | flaky / mutation / interface | saved |
|---|---|---|---|---|---|
| 20 | 19 | 19 | 19 | 19 | **18** |

* 9 Track A + 9 Track B tasks, 6 target files, 9 task types (`new-helper`, `edge-case`, `validation`, `behavior-change`, `cross-module-feature`, and four bug kinds), difficulties easy 11 / medium 4 / hard 3.
* Not saved: one task that kept failing Gate 1 after 2 repair attempts (a simulated unrepairable model mistake), and one Track B bug rejected as a near-duplicate (TF-IDF similarity 1.00 with another bug in the same function).
* The healer ran 7 times: 5 repairs succeeded (always-passing test, import error, patch that did not apply, ...), 2 attempts failed on the unrepairable task.
* Every saved task passed the flakiness check (3 identical runs). Average mutation score **0.96** over the 17 tasks that have mutable code (one-line wrappers such as `return pricing.subtotal(...)` have no mutation sites and are not scored).

Pass@1 of the three simulated models (one attempt per task, hidden tests plus regression suite):

| Model | Pass@1 | easy | medium | hard | Track A | Track B |
|---|---|---|---|---|---|---|
| mock-strong | 0.94 (17/18) | 1.00 | 1.00 | 0.67 | 1.00 | 0.89 |
| mock-medium | 0.83 (15/18) | 0.91 | 0.50 | 1.00 | 0.78 | 0.89 |
| mock-weak | 0.44 (8/18) | 0.55 | 0.50 | 0.00 | 0.33 | 0.56 |

`results/report.html` (self-contained, charts embedded) contains the funnel, the diversity table (type x difficulty x files), the Pass@1 chart and the list of tasks.
`results/` is git-ignored; regenerate it with `python main.py run-all --seed 42`. The generated bank in `tasks/` is committed as evidence.

## Limitations

* **The default `run-all` numbers use a mock LLM.** On the sample repo, task content comes from a library of 14 hand-written feature specs and 20 bug-report probes; the "models" in the benchmark are simulations that know the reference patch and solve tasks with a difficulty-dependent probability. They prove that the pipeline, gates and benchmark work end to end, not how good any real model is. The click, zod and jsoncpp tasks were generated by a real model (`gemini-2.5-flash`).
* **Only Gemini has been used live.** The Groq, DeepSeek and NVIDIA providers are written against their documented APIs and tested with a fake transport; they are configured as fallbacks but no task so far was produced by them.
* **Small benchmark.** Pass@1 is measured on 5 click tasks with one real model, so it shows the harness works rather than ranking models. Difficulty labels are heuristics (changed lines, files, modules touched), refined by `eval` only where real models were run.
* **Harbor on Windows runs in a container.** The native Harbor CLI crashes on Windows, so `harbor.runner: auto` runs Harbor 0.25.0 in the `docker/harbor-runner` image, driving the host Docker daemon.
* **The full click suite is slow on a busy machine.** The web UI's validation proof runs all of click's existing tests, which takes about 30 seconds on an idle machine and a few minutes under load.
* **Mutation score is a proxy.** Equivalent mutants cannot be killed, so a perfect score is not expected; the threshold is 0.5.
* Track B reports are symptom-level but still name the public API used in the examples; the injected bugs are single-site.

## Future work

More language profiles (Go, Java, Rust) next to the existing Python, TypeScript and C++ ones; zod and jsoncpp tasks in the web UI; measured difficulty from large-scale real model solve rates; pass@k with sampling; Docker image with a pre-warmed pytest cache for faster validation; richer task types (performance, multi-file bugs).
