import json

import pytest

from src import llm
from src.llm import HTTPProvider, LLMClient, LLMError
from src.schemas import LLMOutputError


def test_from_spec_variants():
    assert LLMClient.from_spec("mock-strong").name == "mock-strong"
    assert LLMClient.from_spec("groq:some-model").provider.model == "some-model"
    assert LLMClient.from_spec("deepseek").provider.model == "deepseek-chat"


def test_unknown_provider_rejected():
    with pytest.raises(LLMError):
        LLMClient("openai")


def test_missing_key_message_names_env_var_only(monkeypatch):
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    with pytest.raises(LLMError, match="GROQ_API_KEY"):
        HTTPProvider("groq").complete_json("generate_a", "s", "u", {})


def test_unknown_mock_kind():
    with pytest.raises(LLMError):
        LLMClient("mock").complete_json("does_not_exist", "s", "u")


@pytest.mark.parametrize("provider,reply", [
    ("groq", {"choices": [{"message": {"content": '```json\n{"ok": true}\n```'}}]}),
    ("deepseek", {"choices": [{"message": {"content": '{"ok": true}'}}]}),
    ("gemini", {"candidates": [{"content": {"parts": [{"text": '{"ok": true}'}]}}]}),
])
def test_http_providers_parse_replies_and_send_key_in_header(monkeypatch, provider, reply):
    monkeypatch.setenv(f"{provider.upper()}_API_KEY", "secret-key")
    seen = {}

    def fake_post(url, headers, payload, timeout=90):
        seen.update(url=url, headers=headers, payload=payload)
        return reply

    monkeypatch.setattr(llm, "_post_json", fake_post)
    assert LLMClient(provider).complete_json("generate_a", "sys", "usr") == {"ok": True}
    assert "secret-key" not in seen["url"] and "secret-key" in json.dumps(seen["headers"])


def test_bad_reply_shape_raises(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "k")
    monkeypatch.setattr(llm, "_post_json", lambda *a, **k: {"unexpected": 1})
    with pytest.raises(LLMOutputError):
        LLMClient("groq").complete_json("generate_a", "s", "u")


def test_no_keys_in_source():
    import pathlib
    text = pathlib.Path(llm.__file__).read_text()
    assert "sk-" not in text and "AIza" not in text
