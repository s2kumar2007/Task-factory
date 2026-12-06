"""The single place where LLM calls happen.

Providers: mock (default, no keys needed), gemini, groq, deepseek, nvidia.
Provider and model come from config/settings.yaml, LLM_PROVIDER / LLM_MODEL, or "provider:model" specs.
API keys come only from the environment: GEMINI_API_KEY, GROQ_API_KEY, DEEPSEEK_API_KEY, NVIDIA_API_KEY.
"""
from __future__ import annotations

import hashlib
import http.client
import json
import os
import ssl
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional

from src.schemas import ROOT, LLMOutputError, parse_llm_json

DEFAULT_CACHE_DIR = ROOT / ".cache" / "llm"
# generic client name: some APIs (Groq via Cloudflare) reject urllib's default User-Agent with HTTP 403
USER_AGENT = "ctf-pipeline/1.0"

DEFAULT_MODELS = {
    "gemini": "gemini-2.5-flash",
    "groq": "openai/gpt-oss-120b",
    "deepseek": "deepseek-chat",
    "nvidia": "nvidia/nemotron-3.5-lightning-30b-a3b",
}
OPENAI_STYLE_URLS = {
    "groq": "https://api.groq.com/openai/v1/chat/completions",
    "deepseek": "https://api.deepseek.com/chat/completions",
    "nvidia": "https://integrate.api.nvidia.com/v1/chat/completions",
}
OPENAI_MODEL_URLS = {
    "groq": "https://api.groq.com/openai/v1/models",
    "deepseek": "https://api.deepseek.com/models",
    "nvidia": "https://integrate.api.nvidia.com/v1/models",
}
GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"

# Every supported provider; "mock" is the offline provider. UI, CLI and service read this list.
PROVIDERS = ["mock", *DEFAULT_MODELS]


def api_key_env(provider: str) -> str:
    """Environment variable that holds the API key for `provider` (e.g. GEMINI_API_KEY)."""
    return f"{provider.upper()}_API_KEY"


class LLMError(RuntimeError):
    """Provider misconfiguration or a failed API call."""


class QuotaExhausted(LLMError):
    """The model's daily request quota is used up (free tiers: e.g. 20 requests/day/model)."""


# Gemini models tried in order when the configured one runs out of daily quota (override: GEMINI_FALLBACK_MODELS).
GEMINI_FALLBACKS = ["gemini-3.5-flash", "gemini-3-flash-preview", "gemini-2.5-flash", "gemini-3.5-flash-lite",
                    "gemini-3.1-flash-lite"]


def _gemini_thinking(model: str) -> Dict[str, Any]:
    """Cap thinking: uncapped, Gemini 3.x can spend the whole output budget thinking and truncate the JSON answer."""
    if model.startswith("gemini-2.5"):
        return {"thinkingBudget": int(os.environ.get("GEMINI_THINKING_BUDGET", "8192"))}
    return {"thinkingLevel": os.environ.get("GEMINI_THINKING_LEVEL", "medium")}


_TRANSIENT_ERRORS = (TimeoutError, ssl.SSLError, http.client.HTTPException, ConnectionError)


def _is_transient_transport_error(exc: BaseException) -> bool:
    """Return True when a network/TLS/timeout exception is safe to retry."""
    if isinstance(exc, _TRANSIENT_ERRORS):
        return True
    reason = getattr(exc, "reason", None)
    return isinstance(reason, _TRANSIENT_ERRORS) or "timed out" in str(exc).lower()


HTTP_RETRY_ATTEMPTS = 6          # 1 try + 5 retries: overloaded free-tier endpoints (HTTP 503) usually recover in < 1 min


def _backoff_seconds(exc: Exception, attempt: int) -> float:
    """Seconds to wait before retry `attempt` (0-based): Retry-After if the server sent one, else 2, 4, 8, 16, 30."""
    try:
        retry_after = float(exc.headers.get("Retry-After"))   # type: ignore[attr-defined]
        return max(1.0, min(retry_after, 60.0))
    except (AttributeError, TypeError, ValueError):
        return float(min(2 ** (attempt + 1), 30))


def _post_json(url: str, headers: Dict[str, str], payload: Dict[str, Any], timeout: int = 60) -> Dict[str, Any]:
    """POST JSON and return the decoded reply. Retries 429/5xx with exponential backoff (honours Retry-After)
    and transient transport/timeout errors once."""
    request = urllib.request.Request(url, data=json.dumps(payload).encode(), headers={"User-Agent": USER_AGENT, **headers}, method="POST")
    attempts = HTTP_RETRY_ATTEMPTS
    for attempt in range(attempts):
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return json.loads(response.read().decode())
        except urllib.error.HTTPError as exc:
            body = ""
            try:
                body = exc.read().decode("utf-8", errors="ignore").strip()
            except Exception:
                pass
            daily = exc.code == 429 and ("PerDay" in body or "per day" in body.lower())
            if daily:   # a daily quota will not recover by waiting: let the caller switch models
                raise QuotaExhausted(f"HTTP 429 daily quota exhausted for {url.split('?')[0]}") from exc
            if exc.code in (429, 500, 502, 503, 504) and attempt < attempts - 1:
                time.sleep(_backoff_seconds(exc, attempt))
                continue
            detail = f" ({body[:180]})" if body else ""
            raise LLMError(f"HTTP {exc.code} from {url.split('?')[0]}{detail}") from exc   # never echo headers or keys
        except (TimeoutError, urllib.error.URLError, ssl.SSLError, http.client.HTTPException, OSError) as exc:
            if attempt < 1 and _is_transient_transport_error(exc):
                time.sleep(2)
                continue
            reason = "read timed out" if isinstance(exc, TimeoutError) else getattr(exc, "reason", str(exc))
            raise LLMError(f"network/timeout error calling {url.split('?')[0]}: {reason}") from exc
    raise LLMError("unreachable")


def _get_json(url: str, headers: Dict[str, str], timeout: int = 30) -> Dict[str, Any]:
    """GET JSON from an endpoint."""
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, **headers}, method="GET")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read().decode())
    except urllib.error.HTTPError as exc:
        raise LLMError(f"HTTP {exc.code} from {url.split('?')[0]}") from exc
    except (TimeoutError, urllib.error.URLError, ssl.SSLError, http.client.HTTPException, OSError) as exc:
        reason = "read timed out" if isinstance(exc, TimeoutError) else getattr(exc, "reason", str(exc))
        raise LLMError(f"network error calling {url.split('?')[0]}: {reason}") from exc


def list_provider_models(provider: str) -> List[str]:
    """Query available model IDs for `provider` when an API key is present."""
    name = provider.lower()
    env_name = f"{name.upper()}_API_KEY"
    key = os.environ.get(env_name)
    if name == "gemini":
        if not key:
            raise LLMError(f"missing API key: set the {env_name} environment variable")
        data = _get_json("https://generativelanguage.googleapis.com/v1beta/models", {"x-goog-api-key": key})
        return sorted(
            str(m["name"]).replace("models/", "")
            for m in (data.get("models") or [])
            if isinstance(m, dict) and "generateContent" in (m.get("supportedGenerationMethods") or [])
        )
    if name not in OPENAI_MODEL_URLS:
        raise LLMError(f"model listing is supported for gemini and OpenAI-compatible providers ({', '.join(sorted(OPENAI_MODEL_URLS))}); got '{provider}'")
    if not key:
        raise LLMError(f"missing API key: set the {env_name} environment variable")
    data = _get_json(OPENAI_MODEL_URLS[name], {"Authorization": f"Bearer {key}"})
    items = data.get("data") or []
    return sorted(str(item["id"]) for item in items if isinstance(item, dict) and "id" in item)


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

    def __init__(
        self, name: str, model: Optional[str] = None, cache: bool = True, cache_dir: Optional[Path] = None,
        api_key: Optional[str] = None,
    ) -> None:
        if name not in DEFAULT_MODELS:
            raise LLMError(f"unknown provider '{name}' (use one of: {', '.join(PROVIDERS)})")
        self.name = name
        self.model = model or DEFAULT_MODELS[name]
        self.cache = cache and os.environ.get("LLM_CACHE", "").strip().lower() not in ("0", "false", "no")
        self.cache_dir = Path(cache_dir) if cache_dir is not None else DEFAULT_CACHE_DIR
        self._explicit_api_key = api_key
        self._lock = threading.Lock()
        self.cache_hits = 0
        self.cache_misses = 0
        self.calls = 0
        self.prompt_tokens = 0
        self.completion_tokens = 0

    def _api_key(self) -> str:
        if self._explicit_api_key:
            return self._explicit_api_key
        env_name = f"{self.name.upper()}_API_KEY"
        key = os.environ.get(env_name)
        if not key:
            raise LLMError(f"missing API key: set the {env_name} environment variable")
        return key

    def _cache_path(self, system: str, user: str, temperature: float = 0.0) -> Path:
        key_data = json.dumps(
            {"provider": self.name, "model": self.model, "system": system, "user": user, "temperature": temperature},
            sort_keys=True,
        ).encode("utf-8")
        digest = hashlib.sha256(key_data).hexdigest()
        return self.cache_dir / f"{digest}.json"

    def complete_json(self, kind: str, system: str, user: str, context: Dict[str, Any]) -> Dict[str, Any]:
        with self._lock:
            self.calls += 1
        temperature = 0.0
        cache_enabled = self.cache and os.environ.get("LLM_CACHE", "").strip().lower() not in ("0", "false", "no")
        cache_file = self._cache_path(system, user, temperature) if cache_enabled else None
        if cache_file is not None and cache_file.exists():
            with self._lock:
                self.cache_hits += 1
            stored = json.loads(cache_file.read_text(encoding="utf-8"))
            return stored["reply"]

        with self._lock:
            self.cache_misses += 1
        key = self._api_key()
        p_tok, c_tok = 0, 0
        if self.name == "gemini":
            # whole-file contexts and long replies (instruction + patch + tests) need far more than 60 s
            timeout = int(os.environ.get("LLM_TIMEOUT_SEC", "300"))
            chain = [m.strip() for m in os.environ.get("GEMINI_FALLBACK_MODELS", ",".join(GEMINI_FALLBACKS)).split(",") if m.strip()]
            chain = [self.model] + [m for m in chain[chain.index(self.model) + 1 if self.model in chain else 0:] if m != self.model]
            reply = None
            for model in chain:
                config: Dict[str, Any] = {"temperature": 0, "responseMimeType": "application/json", "maxOutputTokens": 65536,
                                          "thinkingConfig": _gemini_thinking(model)}
                payload = {
                    "systemInstruction": {"parts": [{"text": system}]},
                    "contents": [{"role": "user", "parts": [{"text": user}]}],
                    "generationConfig": config,
                }
                headers = {"Content-Type": "application/json", "x-goog-api-key": key}
                try:
                    try:
                        reply = _post_json(GEMINI_URL.format(model=model), headers, payload, timeout=timeout)
                    except LLMError as exc:
                        if "HTTP 400" not in str(exc) or isinstance(exc, QuotaExhausted):
                            raise
                        config.pop("thinkingConfig")      # model without a thinking control
                        reply = _post_json(GEMINI_URL.format(model=model), headers, payload, timeout=timeout)
                except QuotaExhausted:
                    print(f"  [llm] {model}: daily quota exhausted, switching to the next Gemini model", flush=True)
                    continue
                if model != self.model:
                    with self._lock:
                        self.model = model          # sticky: later calls go straight to the working model
                break
            if reply is None:
                raise LLMError(f"daily quota exhausted for every Gemini model in {chain}")
            usage = reply.get("usageMetadata") or {}
            p_tok = int(usage.get("promptTokenCount") or 0)
            c_tok = int(usage.get("candidatesTokenCount") or 0)
            try:
                # newer Gemini models may split one answer over several parts (and add thought parts): join them
                parts = reply["candidates"][0]["content"]["parts"]
                text = "".join(str(p.get("text", "")) for p in parts if isinstance(p, dict) and not p.get("thought"))
                if not text.strip():
                    reason = reply["candidates"][0].get("finishReason", "")
                    raise LLMOutputError(f"empty Gemini reply (finishReason={reason})")
            except (KeyError, IndexError, TypeError) as exc:
                raise LLMOutputError("unexpected Gemini reply shape") from exc
        else:
            payload: Dict[str, Any] = {
                "model": self.model,
                "temperature": 0,
                "response_format": {"type": "json_object"},
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            }
            if self.name == "nvidia":
                # Cap runaway generation and disable hidden reasoning on NVIDIA NIM models.
                # cap runaway generation (task replies = instruction + patch + tests need ~4-12k tokens)
                payload["max_tokens"] = int(os.environ.get("NVIDIA_MAX_TOKENS", "16384"))
                payload["chat_template_kwargs"] = {"thinking": False}
            headers = {"Content-Type": "application/json", "Authorization": f"Bearer {key}"}
            timeout = int(os.environ.get("LLM_TIMEOUT_SEC", "300"))
            try:
                reply = _post_json(OPENAI_STYLE_URLS[self.name], headers, payload, timeout=timeout)
            except LLMError as exc:
                if "HTTP 400" in str(exc) or "HTTP 422" in str(exc):
                    fallback_payload = {k: v for k, v in payload.items() if k not in ("response_format", "chat_template_kwargs")}
                    reply = _post_json(OPENAI_STYLE_URLS[self.name], headers, fallback_payload, timeout=timeout)
                else:
                    raise
            usage = reply.get("usage") or {}
            p_tok = int(usage.get("prompt_tokens") or 0)
            c_tok = int(usage.get("completion_tokens") or 0)
            try:
                text = reply["choices"][0]["message"]["content"]
            except (KeyError, IndexError, TypeError) as exc:
                raise LLMOutputError(f"unexpected {self.name} reply shape") from exc
            if not isinstance(text, str) or not text.strip():
                raise LLMOutputError(f"empty {self.name} reply content")
        with self._lock:
            self.prompt_tokens += p_tok
            self.completion_tokens += c_tok
        parsed = parse_llm_json(text)
        if cache_file is not None:
            cache_file.parent.mkdir(parents=True, exist_ok=True)
            cache_file.write_text(
                json.dumps(
                    {
                        "provider": self.name,
                        "model": self.model,
                        "reply": parsed,
                        "usage": {"prompt_tokens": p_tok, "completion_tokens": c_tok},
                    },
                    sort_keys=True,
                ),
                encoding="utf-8",
            )
        return parsed

    def supported_slots(self, track: str) -> Optional[List[str]]:
        return None   # a real model can attempt any slot


class LLMClient:
    """What the rest of the code uses: `client.complete_json(kind, system, user, context)`."""

    def __init__(
        self, provider: str = "mock", model: Optional[str] = None, cache: bool = True, cache_dir: Optional[Path] = None,
        api_key: Optional[str] = None,
    ) -> None:
        provider = provider.lower()
        self.provider = (
            MockProvider(model or "mock")
            if provider.startswith("mock")
            else HTTPProvider(provider, model, cache=cache, cache_dir=cache_dir, api_key=api_key)
        )
        self.name = self.provider.name if self.provider.name != "mock" else (model or "mock")
        self._mock_calls = 0

    @property
    def stats(self) -> Dict[str, int]:
        if isinstance(self.provider, HTTPProvider):
            return {
                "calls": self.provider.calls,
                "cache_hits": self.provider.cache_hits,
                "cache_misses": self.provider.cache_misses,
                "prompt_tokens": self.provider.prompt_tokens,
                "completion_tokens": self.provider.completion_tokens,
            }
        return {
            "calls": self._mock_calls,
            "cache_hits": 0,
            "cache_misses": 0,
            "prompt_tokens": 0,
            "completion_tokens": 0,
        }

    @classmethod
    def from_spec(cls, spec: str, default_provider: str = "mock", cache: bool = True) -> "LLMClient":
        """'mock-strong' | 'groq' | 'groq:llama-3.3-70b-versatile' | 'gemini:gemini-2.0-flash'."""
        if spec.startswith("mock"):
            return cls("mock", spec, cache=cache)
        provider, _, model = spec.partition(":")
        return cls(provider or default_provider, model or None, cache=cache)

    def complete_json(self, kind: str, system: str, user: str, context: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        if not isinstance(self.provider, HTTPProvider):
            self._mock_calls += 1
        return self.provider.complete_json(kind, system, user, context or {})

    def supported_slots(self, track: str) -> Optional[List[str]]:
        return self.provider.supported_slots(track)
