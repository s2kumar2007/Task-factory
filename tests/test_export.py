import json
from pathlib import Path

from src.bank import TaskBank, export_tasks
from src.generator import Candidate
from src.sandbox import Sandbox
from src.schemas import Difficulty, PackageLayoutSettings, TaskMetadata, Track, ValidationInfo
from src.validators import load_task_dir

REPO = Path(__file__).resolve().parents[1] / "repos" / "sample-shop-api"


def test_custom_package_layout_and_swebench_export(tmp_path):
    layout = PackageLayoutSettings(
        instruction_file="problem.md",
        write_prompt_alias=False,
        solution_patch_file="fix.diff",
        test_file="tests_hidden.py",
        metadata_json_file="meta.json",
        metadata_toml_file="pkg.toml",
    )
    src_task = Path(__file__).resolve().parents[1] / "tasks" / "a-cart-new-helper-s42"
    loaded_orig = load_task_dir(src_task)

    tasks_dir = tmp_path / "tasks"
    bank = TaskBank(tasks_dir, layout=layout)
    meta = TaskMetadata(
        task_id="a-cart-new-helper-s42", repo="sample-shop-api", track=Track.A,
        difficulty=Difficulty.medium, category="new-helper", target_files=["shop/cart.py"],
        provider="mock", model="mock", validation=ValidationInfo(),
    )
    saved = bank.save(loaded_orig, meta, base_commit="abc123", created_with={"provider": "mock", "model": "mock"}, seed=42)
    assert (saved / "problem.md").exists() and not (saved / "prompt.md").exists()
    assert (saved / "fix.diff").exists() and (saved / "tests_hidden.py").exists() and (saved / "pkg.toml").exists()

    reloaded = load_task_dir(saved, layout=layout)
    assert reloaded.prompt_md == loaded_orig.prompt_md

    out_jsonl = export_tasks(tasks_dir, REPO, Sandbox(mode="local"), tmp_path / "exported", layout="swebench", package_layout=layout)
    lines = out_jsonl.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    row = json.loads(lines[0])
    assert row["instance_id"] == "a-cart-new-helper-s42"
    assert row["base_commit"] == "abc123"
    assert row["problem_statement"] and row["patch"] and row["test_patch"]
    assert len(row["FAIL_TO_PASS"]) >= 1
    assert len(row["PASS_TO_PASS"]) >= 30
