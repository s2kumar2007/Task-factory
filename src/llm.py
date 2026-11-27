"""The single place where LLM calls happen.

Providers: mock (default, no keys needed), gemini, groq, deepseek.
Provider and model come from config/settings.yaml or LLM_PROVIDER / LLM_MODEL.
API keys come only from the environment: GEMINI_API_KEY, GROQ_API_KEY, DEEPSEEK_API_KEY.
"""
from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from typing import Any, Dict, List, Optional

from src.schemas import LLMOutputError, parse_llm_json

DEFAULT_MODELS = {"gemini": "gemini-2.0-flash", "groq": "llama-3.3-70b-versatile", "deepseek": "deepseek-chat"}
OPENAI_STYLE_URLS = {
    "groq": "https://api.groq.com/openai/v1/chat/completions",
    "deepseek": "https://api.deepseek.com/chat/completions",
}
GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"


class LLMError(RuntimeError):
    """Provider misconfiguration or a failed API call."""


def _post_json(url: str, headers: Dict[str, str], payload: Dict[str, Any], timeout: int = 90) -> Dict[str, Any]:
    """POST JSON and return the decoded reply. Retries twice on 429 / 5xx."""
    request = urllib.request.Request(url, data=json.dumps(payload).encode(), headers=headers, method="POST")
    for attempt in range(3):
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return json.loads(response.read().decode())
        except urllib.error.HTTPError as exc:
            if exc.code in (429, 500, 502, 503) and attempt < 2:
                time.sleep(2 * (attempt + 1))
                continue
            raise LLMError(f"HTTP {exc.code} from {url.split('?')[0]}") from exc   # never echo headers or keys
        except urllib.error.URLError as exc:
            raise LLMError(f"network error calling {url.split('?')[0]}: {exc.reason}") from exc
    raise LLMError("unreachable")


class MockProvider:
    """Deterministic offline provider. Answers come from src/mock_library.py (canned, realistic bundles)."""

    name = "mock"

    def __init__(self, model: str = "mock") -> None:
        self.model = model

    def complete_json(self, kind: str, system: str, user: str, context: Dict[str, Any]) -> Dict[str, Any]:
        from src import mock_library

        handler = getattr(mock_library, f"mock_{kind}", None)
        if handler is None:
            raise LLMError(f"mock provider has no handler for '{kind}'")
        return handler({**context, "model": self.model})

    def supported_slots(self, track: str) -> Optional[List[str]]:
        from src import mock_library

        return mock_library.supported_slots(track)


class HTTPProvider:
    """Gemini, Groq or DeepSeek through their REST APIs."""

    def __init__(self, name: str, model: Optional[str] = None) -> None:
        if name not in DEFAULT_MODELS:
            raise LLMError(f"unknown provider '{name}' (use mock, gemini, groq or deepseek)")
        self.name = name
        self.model = model or DEFAULT_MODELS[name]

    def _api_key(self) -> str:
        env_name = f"{self.name.upper()}_API_KEY"
        key = os.environ.get(env_name)
        if not key:
            raise LLMError(f"missing API key: set the {env_name} environment variable")
        return key

    def complete_json(self, kind: str, system: str, user: str, context: Dict[str, Any]) -> Dict[str, Any]:
        key = self._api_key()
        if self.name == "gemini":
            payload = {
                "systemInstruction": {"parts": [{"text": system}]},
                "contents": [{"role": "user", "parts": [{"text": user}]}],
                "generationConfig": {"temperature": 0, "responseMimeType": "application/json"},
            }
            reply = _post_json(GEMINI_URL.format(model=self.model), {"Content-Type": "application/json", "x-goog-api-key": key}, payload)
            try:
                text = reply["candidates"][0]["content"]["parts"][0]["text"]
            except (KeyError, IndexError, TypeError) as exc:
                raise LLMOutputError("unexpected Gemini reply shape") from exc
        else:
            payload = {
                "model": self.model,
                "temperature": 0,
                "response_format": {"type": "json_object"},
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            }
            reply = _post_json(OPENAI_STYLE_URLS[self.name], {"Content-Type": "application/json", "Authorization": f"Bearer {key}"}, payload)
            try:
                text = reply["choices"][0]["message"]["content"]
            except (KeyError, IndexError, TypeError) as exc:
                raise LLMOutputError(f"unexpected {self.name} reply shape") from exc
        return parse_llm_json(text)

    def supported_slots(self, track: str) -> Optional[List[str]]:
        return None   # a real model can attempt any slot


class LLMClient:
    """What the rest of the code uses: `client.complete_json(kind, system, user, context)`."""

    def __init__(self, provider: str = "mock", model: Optional[str] = None) -> None:
        provider = provider.lower()
        self.provider = MockProvider(model or "mock") if provider.startswith("mock") else HTTPProvider(provider, model)
        self.name = self.provider.name if self.provider.name != "mock" else (model or "mock")

    @classmethod
    def from_spec(cls, spec: str, default_provider: str = "mock") -> "LLMClient":
        """'mock-strong' | 'groq' | 'groq:llama-3.3-70b-versatile' | 'gemini:gemini-2.0-flash'."""
        if spec.startswith("mock"):
            return cls("mock", spec)
        provider, _, model = spec.partition(":")
        return cls(provider or default_provider, model or None)

    def complete_json(self, kind: str, system: str, user: str, context: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        return self.provider.complete_json(kind, system, user, context or {})

    def supported_slots(self, track: str) -> Optional[List[str]]:
        return self.provider.supported_slots(track)
