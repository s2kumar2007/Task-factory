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
