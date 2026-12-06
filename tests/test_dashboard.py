from dashboard import app as dash_app


def test_dashboard_imports_and_read_only_flags(monkeypatch):
    monkeypatch.delenv("FACTORY_READ_ONLY", raising=False)
    assert dash_app.is_read_only() is False
    assert dash_app.visible_sections(False) == [
        "Repository Setup", "Generate Tasks", "Results & Benchmark", "Saved Tasks",
    ]
    assert dash_app.visible_tabs(False) == dash_app.visible_sections(False)

    monkeypatch.setenv("FACTORY_READ_ONLY", "1")
    assert dash_app.is_read_only() is True
    assert dash_app.visible_sections(True) == ["Results & Benchmark", "Saved Tasks"]
    assert dash_app.visible_tabs(True) == ["Results & Benchmark", "Saved Tasks"]


def test_provider_labels_cover_every_registered_provider():
    from src.llm import PROVIDERS
    labels = [dash_app.provider_label(p) for p in PROVIDERS]
    assert all(labels) and len(set(labels)) == len(PROVIDERS)
