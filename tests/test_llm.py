import json

import pytest

from src import llm
from src.llm import HTTPProvider, LLMClient, LLMError
from src.schemas import LLMOutputError


@pytest.fixture(autouse=True)
def isolated_cache(monkeypatch, tmp_path):
    monkeypatch.setattr(llm, "DEFAULT_CACHE_DIR", tmp_path / "llm_cache")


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


def test_cache_hit_miss_and_no_secrets(monkeypatch, tmp_path):
    monkeypatch.setenv("GROQ_API_KEY", "super-secret-key")
    monkeypatch.delenv("LLM_CACHE", raising=False)
    net_calls = 0

    def fake_post(url, headers, payload, timeout=90):
        nonlocal net_calls
        net_calls += 1
        return {"choices": [{"message": {"content": json.dumps({"n": net_calls})}}]}

    monkeypatch.setattr(llm, "_post_json", fake_post)
    client = LLMClient("groq", cache=True, cache_dir=tmp_path / "c")
    assert client.complete_json("generate_a", "sys", "prompt-1") == {"n": 1}
    assert client.complete_json("generate_a", "sys", "prompt-1") == {"n": 1}
    assert net_calls == 1
    assert client.stats == {"calls": 2, "cache_hits": 1, "cache_misses": 1, "prompt_tokens": 0, "completion_tokens": 0}

    assert client.complete_json("generate_a", "sys", "prompt-2") == {"n": 2}
    assert net_calls == 2
    assert client.stats == {"calls": 3, "cache_hits": 1, "cache_misses": 2, "prompt_tokens": 0, "completion_tokens": 0}

    cached_files = list((tmp_path / "c").glob("*.json"))
    assert len(cached_files) == 2
    for f in cached_files:
        text = f.read_text(encoding="utf-8")
        assert "super-secret-key" not in text and "Authorization" not in text


def test_llm_cache_env_disabled(monkeypatch, tmp_path):
    monkeypatch.setenv("GROQ_API_KEY", "k")
    monkeypatch.setenv("LLM_CACHE", "0")
    net_calls = 0

    def fake_post(url, headers, payload, timeout=90):
        nonlocal net_calls
        net_calls += 1
        return {"choices": [{"message": {"content": json.dumps({"n": net_calls})}}]}

    monkeypatch.setattr(llm, "_post_json", fake_post)
    client = LLMClient("groq", cache=True, cache_dir=tmp_path / "c")
    assert client.complete_json("generate_a", "sys", "same") == {"n": 1}
    assert client.complete_json("generate_a", "sys", "same") == {"n": 2}
    assert net_calls == 2
    assert client.stats["cache_hits"] == 0


def test_real_providers_never_import_mock_library(monkeypatch, tmp_path):
    import sys
    monkeypatch.delitem(sys.modules, "src.mock_library", raising=False)
    for provider in ("groq", "deepseek", "nvidia", "gemini"):
        monkeypatch.setenv(f"{provider.upper()}_API_KEY", "k")
        if provider == "gemini":
            reply = {"candidates": [{"content": {"parts": [{"text": '{"ok": true}'}]}}]}
        else:
            reply = {"choices": [{"message": {"content": '{"ok": true}'}}]}
        monkeypatch.setattr(llm, "_post_json", lambda *a, _r=reply, **k: _r)
        client = LLMClient(provider, cache=False, cache_dir=tmp_path / "c")
        assert client.complete_json("generate_a", "s", "u") == {"ok": True}
        assert client.supported_slots("A") is None
        assert "src.mock_library" not in sys.modules


def test_openai_style_retries_without_response_format_or_kwargs_on_400(monkeypatch, tmp_path):
    monkeypatch.setenv("GROQ_API_KEY", "gr-key")
    seen_groq = []

    def fake_post_groq(url, headers, payload, timeout=60):
        seen_groq.append(payload)
        if "response_format" in payload:
            raise LLMError("HTTP 400 from https://api.groq.com/openai/v1/chat/completions")
        return {"choices": [{"message": {"content": 'Here is JSON:\n```json\n{"ok": true}\n```'}}]}

    monkeypatch.setattr(llm, "_post_json", fake_post_groq)
    assert LLMClient("groq", cache=False, cache_dir=tmp_path / "c").complete_json("generate_a", "s", "u") == {"ok": True}
    assert len(seen_groq) == 2 and "response_format" in seen_groq[0] and "response_format" not in seen_groq[1]

    monkeypatch.setenv("NVIDIA_API_KEY", "nv-key")
    seen_nvidia = []

    def fake_post_nvidia(url, headers, payload, timeout=60):
        seen_nvidia.append(payload)
        if "chat_template_kwargs" in payload:
            raise LLMError("HTTP 400 from https://integrate.api.nvidia.com/v1/chat/completions")
        return {"choices": [{"message": {"content": '{"ok": true}'}}]}

    monkeypatch.setattr(llm, "_post_json", fake_post_nvidia)
    assert LLMClient("nvidia", cache=False, cache_dir=tmp_path / "c2").complete_json("generate_a", "s", "u") == {"ok": True}
    assert len(seen_nvidia) == 2
    assert seen_nvidia[0].get("chat_template_kwargs") == {"thinking": False}
    assert "response_format" in seen_nvidia[0]
    assert "chat_template_kwargs" not in seen_nvidia[1] and "response_format" not in seen_nvidia[1]


def test_post_json_retries_ssl_and_timeout_and_wraps_into_llm_error(monkeypatch):
    import ssl

    calls = 0

    class FakeResp:
        def __init__(self, body: bytes):
            self._body = body

        def read(self):
            return self._body

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(llm.time, "sleep", lambda *_: None)

    def flaky_ssl_then_ok(req, timeout=60):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise ssl.SSLError("DECRYPTION_FAILED_OR_BAD_RECORD_MAC")
        return FakeResp(b'{"ok": true}')

    monkeypatch.setattr(llm.urllib.request, "urlopen", flaky_ssl_then_ok)
    assert llm._post_json("https://example.test/v1", {}, {}) == {"ok": True}
    assert calls == 2

    def always_timeout(req, timeout=60):
        raise TimeoutError("read operation timed out")

    monkeypatch.setattr(llm.urllib.request, "urlopen", always_timeout)
    with pytest.raises(LLMError, match="read timed out"):
        llm._post_json("https://example.test/v1", {}, {})


def test_list_models_cli_with_and_without_key(monkeypatch, capsys):
    import main as cli

    monkeypatch.delenv("NVIDIA_API_KEY", raising=False)
    assert cli.main(["list-models", "--provider", "nvidia"]) == 1
    assert "NVIDIA_API_KEY" in capsys.readouterr().out

    monkeypatch.setenv("NVIDIA_API_KEY", "nv-key")
    monkeypatch.setattr(llm, "_get_json", lambda url, headers, timeout=30: {"data": [{"id": "b"}, {"id": "a"}]})
    assert cli.main(["list-models", "--provider", "nvidia"]) == 0
    assert capsys.readouterr().out.splitlines() == ["a", "b"]


def test_token_usage_tracked_for_openai_and_gemini(monkeypatch, tmp_path):
    monkeypatch.setenv("GROQ_API_KEY", "k")
    monkeypatch.setenv("GEMINI_API_KEY", "k")

    def fake_post(url, headers, payload, timeout=90):
        if "generativelanguage" in url:
            return {
                "candidates": [{"content": {"parts": [{"text": '{"ok": true}'}]}}],
                "usageMetadata": {"promptTokenCount": 120, "candidatesTokenCount": 30},
            }
        return {
            "choices": [{"message": {"content": '{"ok": true}'}}],
            "usage": {"prompt_tokens": 100, "completion_tokens": 25},
        }

    monkeypatch.setattr(llm, "_post_json", fake_post)
    g_client = LLMClient("groq", cache=True, cache_dir=tmp_path / "c")
    g_client.complete_json("generate_a", "s", "u")
    g_client.complete_json("generate_a", "s", "u")  # cache hit does not add network tokens
    assert g_client.stats == {"calls": 2, "cache_hits": 1, "cache_misses": 1, "prompt_tokens": 100, "completion_tokens": 25}

    gem_client = LLMClient("gemini", cache=False, cache_dir=tmp_path / "c")
    gem_client.complete_json("generate_a", "s", "u2")
    assert gem_client.stats == {"calls": 1, "cache_hits": 0, "cache_misses": 1, "prompt_tokens": 120, "completion_tokens": 30}
