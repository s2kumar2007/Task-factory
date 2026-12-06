import json
from pathlib import Path

import pytest

from src.analyzer import analyze_repo
from src.bank import TaskBank
from src.generator import generate_track_a, generate_track_b, make_task_id
from src.healer import validate_with_repair
from src.llm import LLMClient
from src.mock_library import fault_for
from src.pipeline import funnel, run_generation
from src.sandbox import Sandbox
from src.schemas import load_settings
from src.validators import Validator

REPO = Path(__file__).resolve().parents[1] / "repos" / "sample-shop-api"
BOX = Sandbox(mode="local")
MOCK = LLMClient("mock")
SETTINGS = load_settings()
VALIDATOR = Validator(REPO, BOX, SETTINGS.validation)


@pytest.fixture(scope="module")
def index():
    return analyze_repo(REPO, BOX)


def test_track_b_candidates_are_buggy_base_plus_reverse_fix(index):
    outcomes = generate_track_b(index, MOCK, REPO, 20, 42)
    assert len(outcomes) >= 15 and all(o.candidate for o in outcomes)
    kinds = {o.candidate.category for o in outcomes}
    assert {"bugfix:off-by-one", "bugfix:flipped-comparison", "bugfix:swapped-bool-op", "bugfix:removed-none-check", "bugfix:wrong-constant"} <= kinds
    cand = outcomes[0].candidate
    assert cand.setup_patch and cand.solution_patch and cand.setup_patch != cand.solution_patch
    assert len(cand.target_files) == 1 and "def " not in cand.prompt_md.split("## What happens")[0]


def test_track_b_prompts_do_not_reveal_the_fix_location(index):
    for o in generate_track_b(index, MOCK, REPO, 20, 42):
        assert "shop/" not in o.candidate.prompt_md and ".py" not in o.candidate.prompt_md


def _pick(index, track, persistent):
    gen = generate_track_a if track == "A" else generate_track_b
    for o in gen(index, MOCK, REPO, 30, 42):
        kind, pers = fault_for(o.candidate.context)
        if kind and pers == persistent:
            return o.candidate
    pytest.skip("no such fault in this seed")


def test_flawed_first_attempt_is_repaired_and_logged(index, tmp_path):
    cand = _pick(index, "A", False)
    log = tmp_path / "repairs.jsonl"
    out = validate_with_repair(cand, VALIDATOR, MOCK, 2, log)
    assert out.result.passed and out.attempts_used == 1
    record = json.loads(log.read_text().splitlines()[0])
    assert record["task_id"] == cand.task_id and record["outcome"] == "fixed" and record["gate"].startswith("gate")


def test_task_bank_writes_swebench_files_and_loads_old_folders(index, tmp_path):
    import tomllib
    from src.validators import load_task_dir

    tasks_dir = tmp_path / "tasks"
    run_generation(SETTINGS, MOCK, BOX, REPO, tasks_dir, tmp_path / "results", tmp_path / "logs", ["A"], 1, 42, echo=lambda *_: None)
    saved = list(tasks_dir.iterdir())
    assert len(saved) == 1
    task_dir = saved[0]
    assert (task_dir / "prompt.md").read_text(encoding="utf-8") == (task_dir / "instruction.md").read_text(encoding="utf-8")
    toml_data = tomllib.loads((task_dir / "task.toml").read_text(encoding="utf-8"))
    assert toml_data["task_id"] == task_dir.name
    assert toml_data["repo"] == REPO.name
    assert toml_data["base_commit"] != ""
    assert toml_data["track"] == "A"
    assert toml_data["seed"] == 42
    assert toml_data["created_with"]["provider"] == "mock"

    # Old folder without instruction.md / task.toml still loads cleanly
    (task_dir / "instruction.md").unlink()
    (task_dir / "task.toml").unlink()
    loaded = load_task_dir(task_dir)
    assert loaded.task_id == task_dir.name and loaded.prompt_md


def test_unrepairable_task_is_discarded_after_two_attempts(index, tmp_path):
    cand = _pick(index, "A", True)
    log = tmp_path / "repairs.jsonl"
    out = validate_with_repair(cand, VALIDATOR, MOCK, 2, log)
    assert not out.result.passed and out.attempts_used == 2 and len(log.read_text().splitlines()) == 2


def test_unusable_repair_reply_is_logged_and_counted(index, tmp_path, monkeypatch):
    cand = _pick(index, "A", False)
    monkeypatch.setattr(MOCK.provider, "complete_json", lambda *a, **k: {"prompt_md": "short"})
    log = tmp_path / "repairs.jsonl"
    out = validate_with_repair(cand, VALIDATOR, MOCK, 2, log)
    assert not out.result.passed and out.attempts_used == 2
    assert json.loads(log.read_text().splitlines()[0])["outcome"] == "unusable_reply"


def test_bank_rejects_same_files_and_category_and_similar_prompts(index, tmp_path):
    from dataclasses import replace

    from src.pipeline import build_metadata
    cands = [o.candidate for o in generate_track_a(index, MOCK, REPO, 14, 42)]
    result = VALIDATOR.run_gates(cands[0])
    bank = TaskBank(tmp_path, 0.8)
    assert bank.check_duplicate(cands[0]) is None
    bank.save(cands[0], build_metadata(cands[0], result, 0, 1.0, SETTINGS))
    assert bank.check_duplicate(cands[0]) is None                        # same id: regeneration, not a duplicate
    clone = replace(cands[0], task_id="a-other-id")
    assert "same target files and category" in bank.check_duplicate(clone)
    similar = replace(clone, category="other-category")
    assert "TF-IDF" in bank.check_duplicate(similar)
    assert bank.check_duplicate(replace(cands[1], task_id="x")) is None   # a different task is accepted
    assert set(p.name for p in (tmp_path / cands[0].task_id).iterdir()) == {
        "prompt.md", "instruction.md", "solution.patch", "test_task.py", "metadata.json", "task.toml",
    }


def test_run_generation_saves_valid_tasks_and_reports_funnel(tmp_path):
    records = run_generation(SETTINGS, MOCK, BOX, REPO, tmp_path / "tasks", tmp_path / "results", tmp_path / "logs",
                             ["A", "B"], 4, 42, echo=lambda *_: None)
    counts = funnel(records)
    assert counts["generated"] == 8 and counts["saved"] >= 5 and counts["generated"] >= counts["gate1"] >= counts["saved"]
    saved = TaskBank(tmp_path / "tasks").task_dirs()
    assert len(saved) == counts["saved"]
    for d in saved:
        meta = json.loads((d / "metadata.json").read_text())
        assert meta["validation"]["gate_1_base_fail"] and meta["validation"]["gate_3_regression_pass"]
        assert VALIDATOR.run_gates(__import__("src.validators", fromlist=["x"]).load_task_dir(d)).passed
    assert (tmp_path / "results" / "generation_log.json").exists()


def test_top_up_rounds_fill_the_bank_without_regenerating_saved_slots(tmp_path):
    cfg = SETTINGS.model_copy(deep=True)
    cfg.validation.flaky_runs, cfg.validation.mutation_count = 2, 2
    tasks_dir = tmp_path / "tasks"
    args = (BOX, REPO, tasks_dir, tmp_path / "results", tmp_path / "logs", ["A"])
    run_generation(cfg, MOCK, *args, 2, 42, echo=lambda *_: None)
    first = {d.name for d in tasks_dir.iterdir()}
    assert len(first) == 2

    cfg.generation.max_rounds, cfg.generation.oversample = 3, 1.0
    lines = []
    records = run_generation(cfg, MOCK, *args, 3, 42, echo=lines.append)
    after = {d.name for d in tasks_dir.iterdir()}
    assert any("2 Track A task(s) already saved" in l for l in lines)
    assert first < after and len(after) == 3
    assert not {r.task_id for r in records} & first      # saved slots are not generated again
