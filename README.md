# coding-task-factory

**Innodata AI Hackathon, Challenge 01: Coding Task Factory.**
A reusable pipeline that turns an existing Python codebase into realistic, *validated* coding tasks.
Every task is a folder with `prompt.md` / `instruction.md` (requirements), `solution.patch` (reference solution), `test_task.py` (automated tests), `metadata.json`, and `task.toml` (SWE-bench-style metadata),
and every saved task has passed three hard validation gates plus flakiness, mutation and interface checks.
The project also benchmarks models on the tasks (Pass@1) and produces a static HTML report as evidence that the tasks are
**different** (diversity table), **reliable** (gates, flakiness, mutation score, failure analysis) and **repeatable** (seeded; two runs give identical output).

## Quick start without the terminal

1. **Windows:** double-click `start.bat` (or run `start.bat` from Explorer).
2. **Mac / Linux:** run `./start.sh`.
3. Your browser opens the **Streamlit web interface** (`dashboard/app.py`) — or launch it from CLI with `python main.py ui`.

*(Optional Docker UI: `docker compose up --build` using `Dockerfile.ui` and `docker-compose.yml`.)*

## How a judge can verify in 3 commands

```bash
pytest -q                                     # full test suite (project + sample repo)
python main.py run-all --seed 42              # end-to-end mock run -> tasks/, results/report.html
python main.py demo                           # <60s live validation proof (base fail -> patch pass -> regression -> removed fail)
```
Or simply launch the web UI (`start.bat` / `./start.sh` / `python main.py ui`) and click through the tabs.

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
pytest                                                      # project tests + the sample repo's own tests
```

## Web interface (`dashboard/app.py`)

Six tabs backed by `src/service.py` (the same functions used by the CLI):
1. **Setup & Repo:** Paste a GitHub URL or local path (+ optional ref), click **Check repo** (`preflight`), pick provider/model, enter an optional session-only API key, and configure track/count/seed.
2. **Generate:** Run task generation in a background thread with a live stage progress bar, live log, funnel chart, failure analysis, and **Cancel** button.
3. **Task Browser:** Filter saved tasks by track/difficulty and inspect instructions, syntax-highlighted patches/tests, metadata, and gate results.
4. **Validation Proof:** Pick any saved task and run the 4-step proof (base fails -> patch passes -> regression passes -> reverse patch fails).
5. **Benchmark:** Run `eval` across multiple model specs with separated **Mock** and **Real model** Pass@1 tables.
6. **Report & Publish:** View `results/report.html`, download `report.html` or `tasks.zip`, export SWE-bench JSONL, or publish to `docs/`.

### Run on any GitHub repository
Pass a GitHub/GitLab HTTPS URL (with optional `@<ref>` or `--ref <branch|tag|sha>`) to `--repo` or the Setup tab:
```bash
python main.py preflight --repo https://github.com/owner/repo@main
python main.py run-all  --repo https://github.com/owner/repo --n 10 --seed 42
```
Clones use `git clone --depth 1 -c core.hooksPath=/dev/null --no-recurse-submodules` into `workspace/<owner>__<name>/<commit>` (size-guarded by `repo_source.max_repo_mb`), and `preflight` installs repo dependencies into an isolated venv inside `workspace/venvs/`.

### Read-only hosted mode
Set `FACTORY_READ_ONLY=1` before starting Streamlit to hide Setup, Generate, Validation Proof, and Benchmark controls and expose only **Task Browser** and **Report & Publish**.

### Publish results with GitHub Pages
Run `python main.py publish-report` (or click **Publish static report** in the Report tab) to copy `docs/index.html`, charts, `docs/results.json`, `docs/.nojekyll`, and `docs/tasks/<id>/`. Then in GitHub: **Settings -> Pages -> Deploy from a branch -> `main` / `/docs`**.

### Safety notes
- Generated tests and patches always execute inside the sandbox (`Docker --network none` when available, otherwise temp dir + subprocess), never directly on your working repo.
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

* **The shipped numbers use a mock LLM.** Task content comes from a library of 14 hand-written feature specs and 20 bug-report probes; the "models" in the benchmark are simulations that know the reference patch and solve tasks with a difficulty-dependent probability. They prove that the pipeline, gates and benchmark work end to end, and that the benchmark separates strong from weak solvers, not how good any real model is. With only 3 to 4 medium/hard tasks the per-difficulty numbers are noisy (mock-medium beats mock-strong on hard by chance).
* **Real providers are untested live.** Gemini/Groq/DeepSeek support is written against their documented REST APIs and tested with a fake transport only. Real models will fail more often at the gates, which is what the healer is for.
* **Docker was not available where this was built.** The Docker path is implemented and covered by a test that is skipped without Docker; all runs here used the local fallback (temp dir + subprocess, network namespace, memory limit).
* **One small source repo** (about 340 lines). The tasks are small; difficulty is a heuristic (changed lines, files, modules touched by the tests), not a measured solve rate.
* **Mutation score is a proxy.** Equivalent mutants cannot be killed, so a perfect score is not expected; the threshold is 0.5.
* Track B reports are symptom-level but still name the public API used in the examples; the injected bugs are single-site.

## Future work

Language adapters (JS/TS, Go, Java, Rust) alongside the Python-only AST/pytest pipeline; several real repositories; measured difficulty from large-scale real model solve rates; pass@k with sampling; Docker image with a pre-warmed pytest cache for faster validation; richer task types (performance, multi-file bugs).
