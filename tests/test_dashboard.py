from dashboard import app as dash_app


def test_dashboard_imports_and_read_only_flags(monkeypatch):
    monkeypatch.delenv("FACTORY_READ_ONLY", raising=False)
    assert dash_app.is_read_only() is False
    assert dash_app.visible_tabs(False) == [
        "Setup & Repo", "Provider & API Key", "Generate", "Task Browser", "Validation Proof", "Benchmark", "Report & Publish",
    ]

    monkeypatch.setenv("FACTORY_READ_ONLY", "1")
    assert dash_app.is_read_only() is True
    assert dash_app.visible_tabs(True) == ["Task Browser", "Report & Publish"]
