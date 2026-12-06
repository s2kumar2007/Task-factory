# BUILD_LOG

## Phase 1: skeleton and sample-shop-api
- Built: folder skeleton, .gitignore, config/settings.yaml, CLI stub (all commands parse), repos/sample-shop-api (shop/ ~340 lines incl. docstrings, 36 passing tests).
- Test result: 36 passed in the sample repo.
- Assumptions:
  - Environment has Python 3.12 (spec says 3.11); code avoids 3.12-only features. The Docker image uses python:3.11-slim as specified.
  - Docker is not installed on this build machine, so the sandbox runs in local mode here (see Phase 2).
  - repos/sample-shop-api has its own git repo (initial commit). The outer repo tracks its files as plain files (its inner .git is untracked), so a fresh clone works; the sandbox re-creates a git repo in each temp copy when .git is missing.
  - No dashboard folder (spec for this run says do not build one).

## Phase 2: docker sandbox with patch apply
- Built: Dockerfile (python:3.11-slim, non-root uid 1000), src/sandbox.py (Sandbox.workspace / run_in_container / apply_patch, make_diff, patch_paths, ensure_git_repo), tests/test_sandbox.py, root pytest.ini (runs project tests plus the sample repo's own tests).
- Test result: 11 passed, 1 skipped (the Docker-only test; Docker is not installed on this machine).
- Assumptions / notes:
  - Docker could not be exercised here. The docker code path (`docker run --network none --memory 512m --user 1000:1000 ...`) is written and covered by a skipif test that runs wherever Docker + the image exist.
  - `sandbox: auto` (default) uses Docker only if the daemon is up and the image exists; otherwise local mode. Local mode still isolates: fresh temp copy, new network namespace via `unshare -rn` (verified: outbound connect fails), RLIMIT_AS 512 MB, 15 s timeout with process-group kill.
  - `git apply` runs on the host inside the temp copy (it only edits text; tests run inside the sandbox). Patches with absolute or `..` paths are rejected.

## Phase 3: schemas, llm wrapper, repo analyzer
- Built: src/schemas.py (strict Pydantic bundles, repo index, task metadata, settings), src/llm.py (mock/gemini/groq/deepseek behind one `LLMClient`; keys only from env), src/analyzer.py (AST index + baseline pytest + module exclusion), pytest runner (`run_pytest`, `parse_junit`) added to src/sandbox.py, src/mock_library.py stub.
- Test result: all project tests pass (schemas, llm incl. HTTP providers with a fake transport, analyzer incl. a deliberately broken module being excluded).
- Assumptions / notes:
  - Extra modules beyond the listed folder structure (needed to keep files small and readable): src/mock_library.py (canned mock answers), later src/mutator.py (AST mutator), src/bank.py (task bank), src/pipeline.py (orchestration).
  - Real providers (Gemini/Groq/DeepSeek) are implemented with urllib and tested only against a fake transport: no API keys or outbound network are available here.
  - A module is excluded when tests/test_<module>.py fails in the baseline run.

## Phase 4: Track A generator
- Built: src/generator.py (planning of distinct module x category slots with a seeded shuffle, Track A prompts, strict bundle validation, test prelude with `require` / `must_run`, difficulty heuristic), src/mock_library.py (14 canned feature/edge-case specs across pricing, inventory, cart, users, orders; patches are computed with difflib from the real repo files), `generate` command (Track A only for now; candidates go to results/candidates/, not yet validated).
- Test result: all tests pass; every mock patch applies cleanly with `git apply`; difficulty heuristic yields easy/medium/hard.
- Assumptions / notes:
  - Gate 1 demands an assertion failure on the base repo, so a shared prelude is prepended to every test_task.py: `require(obj, "name")` asserts that a not-yet-implemented attribute exists, `must_run(fn, ...)` turns unexpected exceptions into `pytest.fail`. The generator adds it automatically; LLM prompts tell the model to use it.
  - Difficulty is estimated (changed lines + extra files + extra shop modules touched by the tests), not requested from the LLM, so it works the same for both tracks.
  - Task id = `<track>-<module>-<category>-s<seed>`, deterministic.

## Phase 5: 3-gate validator (MILESTONE: one task validated end to end)
- Built: src/validators.py (Gate 1 base fails with an assertion failure, Gate 2 patch makes test_task.py pass, Gate 3 existing tests pass; each gate runs in its own fresh workspace), `validate` command, tests with one good task and broken ones (patch will not apply, test always passes, import error, syntax error, non-assertion error, infinite loop timeout, wrong solution, regression-breaking solution).
- Test result: all pass. `python main.py validate --task results/candidates/a-pricing-new-helper-s42` prints gate1/2/3 PASS. All 14 mock Track A candidates pass the three gates.
- Assumptions / notes:
  - "Assertion failure" = junit failure message starting with `assert`, `AssertionError` or `Failed:` (pytest.fail / DID NOT RAISE). Any other exception type, any collection error and any timeout fails Gate 1.
  - Gate 3 runs the repo's `tests/` directory (without test_task.py).
  - `validate` accepts any folder with prompt.md, solution.patch, test_task.py (and bug.patch for Track B).

## Phase 6: repair loop, bug injection, task bank
- Built: src/mutator.py (AST site finder + exact text replacement: off-by-one, flipped-comparison, swapped-bool-op, removed-none-check, wrong-constant, plus arithmetic-swap for scoring), Track B in src/generator.py (buggy code = starting state via `bug.patch`, reference solution = diff back to the original, LLM/mock writes a symptom-only bug report and the test), 20 mock bug-report probes, src/healer.py (max 2 repair attempts, every attempt logged to logs/repairs.jsonl, discard if still failing), src/bank.py (tasks/<id>/ with prompt.md, solution.patch, test_task.py, metadata.json; duplicate = same target files + category, or TF-IDF prompt similarity > 0.8), src/pipeline.py (generate -> validate with repair -> diversity filter -> save, funnel records in results/generation_log.json), full `generate` command.
- Test result: 110 passed, 1 skipped (Docker). Example run `python main.py generate --track both --n 10 --seed 42`: 20 generated -> 18 saved; 1 task discarded after 2 failed repairs (simulated unrepairable model mistake), 1 near-duplicate rejected by the TF-IDF filter, 6 tasks repaired after a first-attempt mistake.
- Assumptions / notes:
  - Track B tasks carry an extra file `bug.patch` (applied to the base repo to create the buggy starting state); `solution.patch` is relative to that buggy state.
  - The mock provider simulates model mistakes (about 1 in 5 first attempts is flawed: always-passing test, import error, or a patch that does not apply; a few are never repaired) so the healer has real work. `mock-clean` is a fault-free variant used by unit tests.
  - Track B tests use `expect_error` / `must_run` (added to the test prelude) so wrong results and wrong exceptions are assertion-style failures for Gate 1.
  - `generate` does not wipe tasks/; the same task id overwrites itself (idempotent). `run-all` will start from an empty bank.

## Phase 7: flakiness, mutation score, interface check, evaluator
- Built: in src/validators.py `flakiness` (3 fresh runs of test_task.py after the patch, signatures must be identical and green), `mutation_score` (up to 10 seeded AST mutations of the code the solution adds or of the functions it changes; killed = tests no longer pass; score = killed/total; min 0.5), `interface_check` (every NEW function/class/method/parameter/constant/field that the tests use must appear in prompt.md); `validate_all` runs them after gates 1-3; src/evaluator.py (model sees prompt.md + top-4 TF-IDF-relevant source files only; patch applied in a fresh sandbox; hidden test + regression suite; failure types patch_apply_error / forbidden_path / empty_patch / hidden_test_failure / regression_failure / timeout / model_error; Pass@1 per model, difficulty and track; results/eval.json); simulated models mock-weak / mock-medium / mock-strong.
- Test result: full suite passes (see Phase 8 for the final count).
- Example (seed 42, 18 saved tasks): Pass@1 mock-weak 0.44, mock-medium 0.83, mock-strong 0.94.
- Assumptions / notes:
  - Mutation score is None (not penalised) for solutions with no mutable code, e.g. a method whose body is a single call.
  - The mock "models" read the reference patch from the task folder and succeed with a difficulty-dependent probability; they prove the benchmark harness works offline, not real model quality. Real models are plugged in with `--models groq:llama-3.3-70b-versatile,gemini:gemini-2.0-flash` plus API keys.
  - A model may reply with `{"patch": ...}` or `{"files": {path: full content}}` (the diff is then computed here); patches touching tests/, test_task.py, conftest.py or pytest.ini are rejected.
  - With larger runs (`--n 20`) a few Track B candidates are equivalent mutants (e.g. swapped and/or in validate_email, off-by-one in remove_stock) that no test can catch; Gate 1 rejects them after the repair attempts, which is the intended behaviour.

## Phase 8: report generation and README
- Built: src/report.py (funnel, diversity and Pass@1 PNG charts; self-contained results/report.html with funnel table, type x difficulty x files table, Pass@1 table, task list; final summary), `report` and `run-all` commands (run-all empties tasks/, results/, logs/, then generate both tracks -> eval 3 mock models -> report -> summary), README (Mermaid architecture, install incl. Docker, one-command run, validation table, results from the real run, limitations, future work).
- Test result: 127 passed, 1 skipped (Docker-only test). `python main.py run-all --seed 42` -> 20 generated, 18 saved (9 Track A + 9 Track B), difficulties easy/medium/hard, average mutation score 0.959, Pass@1 mock-weak 0.44 / mock-medium 0.83 / mock-strong 0.94. Three consecutive runs gave byte-identical task files, identical gate results, funnel and eval.json (only wall-clock timings differ).
- Assumptions / notes:
  - `run-all` got an optional `--n` (tasks per track, default from settings) besides the required `--seed`.
  - The committed tasks/ bank is the output of the final `run-all --seed 42`; results/ and logs/ are git-ignored as specified.
  - Nothing was cut from the simplification list except what the environment forced: Docker was unavailable, so all runs used the local sandbox. The LLM bug injector was not built (AST mutator only), as allowed by simplification rule 2; mutation count stayed at 10.

## Final checklist
- pytest passes for the whole project: yes (127 passed, 1 skipped).
- run-all --seed 42 with the mock provider: 18 verified tasks (>= 15) across both tracks, 3 difficulty levels: yes.
- Two runs with seed 42 identical: yes (compared task ids, task files, gate results, eval.json, funnel).
- results/report.html with funnel, diversity table and Pass@1 chart: yes.
- Every saved task passes gates 1-3 and the flakiness check: yes (metadata.json of each task).
- README complete, commands verified: yes.
- One commit per phase, clean tree: see git log.

## Real-LLM Readiness & Repo-Agnostic Updates (Changes 1-7)
- **Change 1 (Full-file fallback):** `TaskBundle` accepts either `solution_patch` or `solution_files` (`Dict[str, str]`); `src/generator.py` builds diffs with `make_diff` and rejects paths outside the repo or inside `tests/`/`test/`. `SYSTEM_A` and `src/healer.py` prefer `solution_files`.
  - Assumption: On Windows, `resource` is unavailable and `Path.write_text` defaults to CRLF; guarded `resource` import/POSIX process-group calls in `src/sandbox.py` and forced `newline="\n"` when writing patches and task files in `src/sandbox.py` and `src/bank.py`.
- **Change 2 (Repo-agnostic):** Added `packages` and `test_dir` to `RepoIndex`; `src/analyzer.py` supports `src/` layout (stripping `src/` from dotted module names and adding `PYTHONPATH=src` in local sandbox), `tests/`/`test/`/root test discovery, and excludes failing baseline modules. Removed hardcoded `"shop"` from `estimate_difficulty` and hardcoded `"repos/sample-shop-api"` from `Settings.repo`. Added `--repo` to `analyze`, `generate`, `validate`, `eval`, `run-all`. Added `repos/text-utils/` (`src/` layout, 22 tests) as a test fixture (tracked as plain files, inner `.git` untracked).
- **Change 3 (Richer Track A context):** `build_prompt_a` includes directly imported repo modules and related existing test names, capped at `generation.max_prompt_chars` (default 24000) while keeping the target file in full and marking truncated context with `[truncated]`.
- **Change 4 (LLM response cache):** `HTTPProvider` caches replies in `.cache/llm/` keyed by SHA-256 of `(provider, model, system, user, temperature)` (no API keys/headers stored). Controlled by `llm.cache: true`, `LLM_CACHE=0`, and `--no-cache`. Call/hit/miss stats are printed in `generate`/`run-all`.
- **Change 5 (SWE-bench task package):** `TaskBank.save` additionally writes `instruction.md` (identical to `prompt.md`) and `task.toml` (`task_id`, `repo`, `base_commit`, `track`, `category`, `difficulty`, `target_files`, `seed`, `[created_with]`). `load_task_dir` remains compatible with older folders.
- **Change 6 (Failure analysis report):** `src/report.py` adds a "Why candidates failed" section to `results/report.html` from `logs/repairs.jsonl` and `results/generation_log.json` (counts per gate, classified failure reasons, and repair success rate per gate).
- **Skipped / Environment limits:** Docker-only test remains skipped (Docker unavailable in this environment); live Gemini/Groq/DeepSeek API calls were not run (no API keys in environment; HTTP provider and cache are verified with fake transports).

## Hackathon Polish & Demo Readiness (Changes 1-8)
- **Change 1 (NVIDIA & provider docs):** Documented `mock`, `gemini`, `groq`, `deepseek`, `nvidia` and their env vars; added `list-models --provider <p>` (`GET /v1/models`) and OpenAI-style retry without `response_format` on HTTP 400/422.
- **Change 2 (LLM bug injector for Track B):** Added `generation.track_b_mode` (`ast | llm | mixed`, default `mixed`), `BugInjectionBundle`, AST single-function + syntax + import validation, `bug_origin` in `metadata.json`/`task.toml`/report, and explicit mock fallback to `ast` with a log line.
- **Change 3 (Multi-file Track A):** Added `refactor-with-behavior` alongside `cross-module-feature`; `Plan.related_files` resolves callers/callees from `RepoIndex` and `build_prompt_a` lists all allowed files.
- **Change 4 (Measured difficulty & separated report):** `evaluate()` computes `measured_difficulty` across real (non-mock) models; `report.html` separates Mock vs Real sections and shows heuristic-vs-measured agreement when real results exist.
- **Change 5 (Run summary):** Tracked calls, cache hits/misses, prompt/completion tokens, optional `llm.price_per_1m_tokens` cost estimate, and wall-clock stage timings into `results/run_summary.json` and `report.html`.
- **Change 6 (Live demo):** Added `python main.py demo` proving base-fail -> patch-pass -> regression-pass -> reverse-patch-fail in <15s with no LLM calls.
- **Change 7 (Configurable layout & JSONL export):** Added `package_layout` in `config/settings.yaml` and `python main.py export-tasks --layout swebench --out exported/` producing SWE-bench-style `tasks.jsonl` with `FAIL_TO_PASS` and `PASS_TO_PASS`.
- **Change 8 (Docs):** Updated `README.md` and `BUILD_LOG.md`.
- **Skipped / Environment limits:** Docker-only tests remain skipped (no Docker daemon); live API calls (`gemini`, `groq`, `deepseek`, `nvidia`) were not executed (no API keys in environment; all HTTP paths, token usage, JSON-mode fallback, and `list-models` are verified with fake transports). Python-only by design (language adapters noted in Future work).

## Web Interface, GitHub URL Input, Preflight & Launchers (Changes 1-6)
- **Change 1 (GitHub URL input):** Added `src/repo_source.py` (`resolve_repo`, `parse_repo_spec`, `validate_git_url`, `git_head`) with `repo_source` settings in `config/settings.yaml`, `--ref` CLI flag, `base_commit` in `metadata.json` and `task.toml`, size/host/credential guards, and bare-remote tests in `tests/test_repo_source.py`.
- **Change 2 (Preflight & dependency setup):** Added `run_preflight` and `setup_repo_venv` in `src/analyzer.py`, `python_exe` support in `src/sandbox.py`, `python main.py preflight`, and clean preflight stops in `generate` / `run-all`.
- **Change 3 (Service layer):** Added `src/service.py` (`environment_check`, `run_preflight`, `list_tasks`, `load_task_details`, `run_demo`, `run_eval`, `build_report`, `publish_static_report`, and single-job background `start_generation`/`get_job`/`cancel_job` with secret scrubbing and `logs/jobs/<id>.log`). Wired `main.py` to call `src/service.py`.
- **Change 4 (Streamlit web UI):** Added `dashboard/app.py` with 6 tabs, sidebar environment diagnostics, session-only API key handling, and `FACTORY_READ_ONLY=1` mode. Verified headless Streamlit serves HTTP 200 (`streamlit 1.62.0`) and unit tests in `tests/test_dashboard.py`.
- **Change 5 (Launchers, static report & CI):** Added `start.bat`, `start.sh`, `Dockerfile.ui`, `docker-compose.yml`, `python main.py ui`, `python main.py publish-report` (`docs/`), and `.github/workflows/tests.yml`.
- **Change 6 (Docs):** Updated `README.md` and `BUILD_LOG.md`.
- **Assumptions / Skipped:** Docker-only tests remain skipped (no Docker daemon in this environment); `Dockerfile.ui` and `docker-compose.yml` were not built/started live due to no Docker daemon; `start.sh` was written for Mac/Linux and not executed directly on Windows.

## UI redesign & reliability fixes
- **Sandbox speed / Gate 1 timeouts:** every sandboxed pytest run auto-loaded third-party plugins (langsmith, anyio, pytest-cov), adding 3-10 s per run and making Gate 1 time out on Windows. `PYTEST_DISABLE_PLUGIN_AUTOLOAD=1` is now set in the local and Docker sandboxes, and Windows system variables (SYSTEMROOT, TEMP, ...) are passed through. Docker runs get a 20 s container start-up grace on top of the test timeout.
- **UI hang after reload:** `service.list_jobs()` called `get_job()` while holding the same non-reentrant lock (deadlock). Fixed, with a regression test. `cancel_job()` no longer marks a still-running worker as cancelled (which allowed a second concurrent job).
- **Windows encoding:** report.html, eval.json, generation_log.json, repairs.jsonl and task files were read/written with the locale code page (cp1252), so non-ASCII LLM output crashed the report preview. All file I/O is now explicit UTF-8.
- **Start-up time:** sklearn is imported lazily; the Docker probe runs in a background thread so a cold Docker Desktop never blocks the first page.
- **Web UI:** rebuilt as a multi-page site (Overview, Repository Setup, Generate Tasks, Saved Tasks, Results & Benchmark) with a theme, stage stepper, preflight checklist, funnel and Pass@1 charts, task search, and choices remembered across reloads.

## Innodata Track 1 alignment (pallets/click + Harbor 0.25)
- **Profiles:** `config/hackathon.yaml` (click 8.3.3, Track A only, 5 tasks, Harbor on) next to the dev profile `config/settings.yaml`. `--config` on the CLI, `$CTF_CONFIG`, or the sidebar profile picker in the web UI select one; nothing about the repository is hard-coded.
- **Harbor exporter (`src/harbor_export.py`):** writes Harbor 0.25 packages (`schema_version = "1.4"`, top-level `base_commit`, `[metadata]` with repo/licence, `[verifier]`, `[agent]`, `[environment]`), a Dockerfile that fetches the exact commit and verifies the hash, `solve.sh` (git apply), `test.sh` + stdlib `compute_reward.py` (regression → 0, else share of fail-to-pass passing). `fail_to_pass` / `pass_to_pass` are measured inside the task's image. `export-harbor --validate` runs the nop (0.0) / oracle (1.0) matrix with the Harbor CLI and writes `results/harbor_validation.json`.
- **Generation yield on a real repository:** the first click run saved 0 of 5. Causes and fixes: (1) Gemini HTTP 503 "high demand" → exponential backoff with Retry-After, 6 attempts; (2) new-feature tests that hit not-yet-existing API (`TypeError: unexpected keyword argument`) were rejected as "non-assertion" failures → accepted for Track A (`validation.accept_missing_api_track_a`), NameError/SyntaxError still rejected; (3) tests that use `utils.x` without importing it → repo modules are auto-imported; (4) corrupt LLM diffs on large files → new `solution_edits` (exact search/replace) format, and diffs are re-applied leniently (`--recount`, blank-context repair) and regenerated cleanly; (5) Gate 3 errors showed pytest progress dots → they now name the broken tests and the first traceback, so the healer can fix them; (6) `generation.oversample` / `max_rounds` keep generating from unused slots until `n_per_track` tasks are saved.
- **Web UI:** profile selector with per-profile remembered choices, tracks limited to what the profile allows, a *Harbor package* stage in the progress stepper, and a Harbor section on *Results & Benchmark* (build / build + validate, nop/oracle table, zip download).
- **Harbor on Windows:** the native Harbor 0.25 CLI segfaults inside its asyncio loop on this Windows/Python 3.13 machine (reward `None` for every run). `harbor.runner: auto` now runs Harbor in a small Linux container (`docker/harbor-runner`, python:3.12-slim + docker CLI + compose) that drives the host's Docker daemon through the socket; host folders are mounted at Docker Desktop's own path (`/run/desktop/mnt/host/c/...`) so Harbor's trial bind mounts resolve.
- **Prompt context:** click modules are 500-3,000 lines and the prompt showed only the first 300, so the model edited code it could not see (most "corrupt patch"/"search not found" rejections). The hackathon profile now sends whole target files (`max_prompt_chars: 120000`), and `solution_edits` matching tolerates indentation differences and copied line numbers.
