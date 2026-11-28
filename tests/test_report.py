import json

from src.report import build_report, failure_analysis


def test_failure_analysis_and_report_html(tmp_path):
    results_dir = tmp_path / "results"
    tasks_dir = tmp_path / "tasks"
    logs_dir = tmp_path / "logs"
    results_dir.mkdir()
    tasks_dir.mkdir()
    logs_dir.mkdir()

    gen_log = {
        "A": [
            {"task_id": "t1", "track": "A", "category": "new-helper", "final_stage": 5, "status": "saved", "failed_check": None, "repair_attempts_used": 1, "note": ""},
            {"task_id": "t2", "track": "A", "category": "edge-case", "final_stage": 1, "status": "discarded", "failed_check": "gate2", "repair_attempts_used": 2, "note": "git apply failed: bad hunk"},
            {"task_id": "t3", "track": "A", "category": "validation", "final_stage": 0, "status": "discarded", "failed_check": "gate1", "repair_attempts_used": 0, "note": "test_task.py PASSES on the base repo"},
        ],
        "B": [],
    }
    (results_dir / "generation_log.json").write_text(json.dumps(gen_log), encoding="utf-8")
    repairs = [
        {"task_id": "t1", "track": "A", "attempt": 1, "gate": "gate1", "error": "collection/import error", "outcome": "fixed"},
        {"task_id": "t2", "track": "A", "attempt": 1, "gate": "gate2", "error": "git apply failed", "outcome": "still_failing_gate2"},
        {"task_id": "t2", "track": "A", "attempt": 2, "gate": "gate2", "error": "test_task.py fails after applying solution.patch", "outcome": "still_failing_gate2"},
    ]
    (logs_dir / "repairs.jsonl").write_text("\n".join(json.dumps(r) for r in repairs) + "\n", encoding="utf-8")

    analysis = failure_analysis(gen_log["A"], repairs)
    assert analysis["by_gate"]["gate1"]["repair_rate"] == "100%"
    assert analysis["by_gate"]["gate2"]["repair_rate"] == "0%"
    assert analysis["by_reason"]["import error"] == 1
    assert analysis["by_reason"]["patch did not apply"] == 1
    assert analysis["by_reason"]["test passes on base"] == 1

    out = build_report(results_dir, tasks_dir, logs_dir)
    html_text = out.read_text(encoding="utf-8")
    assert "Why candidates failed" in html_text
    assert "Repair success rate" in html_text
    assert "patch did not apply" in html_text
    assert "100%" in html_text
