import time
from pathlib import Path

import pytest

from src import service


def test_environment_check_and_task_listing():
    env = service.environment_check()
    assert env["python_version"] and isinstance(env["git_available"], bool)
    assert env["sandbox_mode"] in ("docker", "local")
    assert env["disk_free_gb"] > 0

    tasks = service.list_tasks()
    assert len(tasks) >= 1
    details = service.load_task_details(tasks[0]["task_id"])
    assert details["instruction"] and details["test_code"] and details["solution_patch"]


def test_background_job_lifecycle_and_single_job_guard(tmp_path):
    jid = service.start_generation({
        "repo": "repos/sample-shop-api",
        "provider": "mock",
        "sandbox_mode": "local",
        "track": "A",
        "n": 1,
        "seed": 42,
        "api_key": "SUPER_SECRET_SHOULD_NOT_LOG",
        "tasks_dir": str(tmp_path / "tasks"),
        "results_dir": str(tmp_path / "results"),
        "logs_dir": str(tmp_path / "logs"),
    })
    with pytest.raises(RuntimeError, match="already running"):
        service.start_generation({"repo": "repos/sample-shop-api", "provider": "mock", "n": 1})

    deadline = time.monotonic() + 300
    job = service.get_job(jid)
    while job["status"] == "running" and time.monotonic() < deadline:
        time.sleep(0.5)
        job = service.get_job(jid)

    assert job["status"] == "completed", job
    assert job["progress"] == 1.0
    assert job["elapsed_sec"] >= 0
    assert job["total_tasks"] >= 1
    assert job["result"]["funnel"]["saved"] >= 1
    log_file = tmp_path / "logs" / "jobs" / f"{jid}.log"
    assert log_file.exists()
    assert "SUPER_SECRET_SHOULD_NOT_LOG" not in log_file.read_text(encoding="utf-8")


def test_cancel_job(tmp_path):
    jid = service.start_generation({
        "repo": "repos/sample-shop-api",
        "provider": "mock",
        "sandbox_mode": "local",
        "track": "A",
        "n": 2,
        "seed": 42,
        "tasks_dir": str(tmp_path / "tasks"),
        "results_dir": str(tmp_path / "results"),
        "logs_dir": str(tmp_path / "logs"),
    })
    assert service.cancel_job(jid) is True
    deadline = time.monotonic() + 300
    while service.get_job(jid)["status"] == "running" and time.monotonic() < deadline:
        time.sleep(0.5)
    assert service.get_job(jid)["status"] == "cancelled"


def test_publish_static_report(tmp_path):
    docs_dir = tmp_path / "docs"
    idx = service.publish_static_report(docs_dir=docs_dir)
    assert idx.exists() and (docs_dir / ".nojekyll").exists() and (docs_dir / "results.json").exists()
    assert any((docs_dir / "tasks").iterdir())
    assert not (docs_dir / "logs").exists() and not (docs_dir / "workspace").exists()


def test_save_provider_key_persists_to_env_and_reloads(monkeypatch, tmp_path):
    monkeypatch.delenv("NVIDIA_API_KEY", raising=False)
    env_file = tmp_path / ".env"
    service.save_provider_key("nvidia", "nvapi-test-123", persist_env=True, env_path=env_file)
    assert "nvapi-test-123" in env_file.read_text(encoding="utf-8")
    monkeypatch.delenv("NVIDIA_API_KEY", raising=False)
    service.load_local_env(env_path=env_file)
    import os
    assert os.environ.get("NVIDIA_API_KEY") == "nvapi-test-123"
