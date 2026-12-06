"""Streamlit web interface for coding-task-factory.

A multi-page workflow (Overview -> Repository -> Generate -> Saved Tasks -> Results & Benchmark),
backed by the same service layer as the CLI (src/service.py).
"""
from __future__ import annotations

import html
import io
import json
import os
import sys
import threading
import zipfile
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import altair as alt
import streamlit as st
import streamlit.components.v1 as components

from src import service
from src.bank import export_tasks
from src.llm import DEFAULT_MODELS, PROVIDERS, LLMError, api_key_env, list_provider_models
from src.pipeline import FUNNEL_STAGES
from src.report import failure_analysis, funnel_counts, load_generation, load_repairs
from src.sandbox import Sandbox, docker_available
from src.schemas import load_settings



def provider_label(provider: str) -> str:
    """Display name for a provider from src.llm.PROVIDERS (new providers need no UI change)."""
    return "Mock (offline demo)" if provider == "mock" else provider.replace("_", " ").title()


def default_repo(settings) -> str:
    """settings.repo, else the first local example repository, else empty."""
    if settings.repo:
        return settings.repo
    found = service.local_repos()
    return found[0]["path"] if found else ""

FUNNEL_LABELS = {
    "generated": "Generated", "gate1": "Gate 1 · base fails", "gate2": "Gate 2 · patch passes",
    "gate3": "Gate 3 · regression", "flaky_mutation": "Flaky + mutation", "saved": "Saved",
}
JOB_STAGES = [("analyze", "Preflight"), ("generate", "Generate"), ("validate", "Validate"), ("report", "Report")]
HARBOR_STAGE = ("harbor", "Harbor package")
TRACK_LABELS = {"both": "Both tracks (A + B)", "A": "Track A · features & behaviour changes", "B": "Track B · bug fixes"}
SERIES_COLOR = "#257de0"  # single-series bars (dataviz reference palette, slot 1)


# ----------------------------------------------------------------------------- helpers kept for tests / CLI
def is_read_only() -> bool:
    return os.environ.get("FACTORY_READ_ONLY", "").strip().lower() in ("1", "true", "yes")


def visible_sections(read_only: bool) -> List[str]:
    if read_only:
        return ["Results & Benchmark", "Saved Tasks"]
    return ["Repository Setup", "Generate Tasks", "Results & Benchmark", "Saved Tasks"]


def visible_tabs(read_only: bool) -> List[str]:
    return visible_sections(read_only)


def _fmt_duration(seconds: float | None) -> str:
    if seconds is None:
        return "calculating..."
    s = max(0, int(round(seconds)))
    m, rem = divmod(s, 60)
    return f"{m}m {rem}s" if m else f"{rem}s"


def _zip_tasks_bytes(tasks_dir: Path) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for p in sorted(tasks_dir.rglob("*")):
            if p.is_file():
                zf.write(p, p.relative_to(tasks_dir.parent))
    return buf.getvalue()


# ----------------------------------------------------------------------------- state & styling
def _opt(name: str, default: Any) -> Any:
    """Persistent option value (survives page switches, unlike widget keys)."""
    return st.session_state.setdefault(f"opt_{name}", default)


def _widget(name: str, default: Any, fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    """Render a widget whose value persists across pages under opt_<name>."""
    wkey = f"w_{name}"
    if wkey not in st.session_state:  # Streamlit drops widget keys on pages where the widget is not drawn
        st.session_state[wkey] = _opt(name, default)
    after: Optional[Callable[[], None]] = kwargs.pop("_after", None)

    def _on_change() -> None:
        st.session_state[f"opt_{name}"] = st.session_state[wkey]
        if after:
            after()

    value = fn(*args, key=wkey, on_change=_on_change, **kwargs)
    st.session_state[f"opt_{name}"] = value
    return value


def _esc(text: Any) -> str:
    return html.escape(str(text))


PREFS_FILE = ROOT / ".cache" / "ui_prefs.json"  # git-ignored; keeps choices across browser reloads
PREF_KEYS = ("provider", "model", "repo_spec", "repo_ref", "sandbox_mode", "val_speed", "track", "n_per_track", "track_b_mode", "seed", "clean_bank")
DEFAULT_PROFILE = "config/settings.yaml"


def current_profile() -> str:
    """The settings profile (config/*.yaml) this browser session works with."""
    return st.session_state.get("opt_profile") or DEFAULT_PROFILE


def _prefs_data() -> Dict[str, Any]:
    """{"profile": <last profile>, "profiles": {<profile>: {key: value}}}; the old flat format maps to the default profile."""
    try:
        raw = json.loads(PREFS_FILE.read_text(encoding="utf-8")) if PREFS_FILE.exists() else {}
    except (OSError, json.JSONDecodeError):
        raw = {}
    if not isinstance(raw, dict):
        raw = {}
    if "profiles" not in raw:
        raw = {"profile": DEFAULT_PROFILE, "profiles": {DEFAULT_PROFILE: {k: v for k, v in raw.items() if k in PREF_KEYS}}}
    return raw


def _apply_profile_prefs(profile: str, data: Dict[str, Any]) -> None:
    """Replace this session's options with the ones saved for `profile` (unsaved ones fall back to the profile's defaults)."""
    for k in PREF_KEYS:
        st.session_state.pop(f"opt_{k}", None)
        st.session_state.pop(f"w_{k}", None)
    for k, v in (data.get("profiles", {}).get(profile) or {}).items():
        if k in PREF_KEYS:
            st.session_state[f"opt_{k}"] = v


def _load_prefs() -> None:
    """Seed this browser session's options from the last saved choices (once per session)."""
    if st.session_state.get("_prefs_loaded"):
        return
    st.session_state["_prefs_loaded"] = True
    data = _prefs_data()
    profile = data.get("profile") or DEFAULT_PROFILE
    if not (ROOT / profile).exists():
        profile = DEFAULT_PROFILE
    st.session_state["opt_profile"] = profile
    _apply_profile_prefs(profile, data)


def _save_prefs() -> None:
    prefs = {k: st.session_state[f"opt_{k}"] for k in PREF_KEYS if f"opt_{k}" in st.session_state}
    profile = current_profile()
    snapshot = (profile, prefs)
    if snapshot != st.session_state.get("_prefs_saved"):
        data = _prefs_data()
        data["profile"] = profile
        data.setdefault("profiles", {})[profile] = prefs
        try:
            PREFS_FILE.parent.mkdir(parents=True, exist_ok=True)
            PREFS_FILE.write_text(json.dumps(data, indent=2), encoding="utf-8")
            st.session_state["_prefs_saved"] = snapshot
        except OSError:
            pass


@st.cache_data(ttl=60, show_spinner=False)
def profile_label(profile: str) -> str:
    """'Hackathon · pallets/click@8.3.3' style label for a config/*.yaml profile."""
    name = Path(profile).stem.replace("_", " ").replace("-", " ")
    name = "Default (dev)" if profile == DEFAULT_PROFILE else name.title()
    try:
        repo = load_settings(ROOT / profile).repo or ""
    except Exception:
        return name
    short = repo.rstrip("/").split("github.com/")[-1] if "github.com/" in repo else Path(repo.split("@")[0]).name
    return f"{name} · {short}" if short else name


CSS = """
<style>
:root { --ctf-ink:#0f172a; --ctf-muted:#64748b; --ctf-line:#e3e6ef; --ctf-brand:#4f46e5; --ctf-brand-soft:#eef2ff;
        --ctf-good:#0f7b3f; --ctf-good-bg:#e7f6ee; --ctf-bad:#b42318; --ctf-bad-bg:#fdecea; --ctf-warn:#9a6700; --ctf-warn-bg:#fff6dd; }
.stAppDeployButton, [data-testid="stDecoration"] { display:none !important; }
.block-container { padding-top: 4.6rem; max-width: 1240px; }
h1, h2, h3 { letter-spacing: -0.01em; }
[data-testid="stMetric"] { background:#fff; border:1px solid var(--ctf-line); border-radius:12px; padding:14px 16px;
                           box-shadow:0 1px 2px rgba(15,23,42,.04); }
[data-testid="stMetricLabel"] p { color:var(--ctf-muted); font-size:.82rem; font-weight:600; text-transform:uppercase; letter-spacing:.03em; }
[data-testid="stVerticalBlockBorderWrapper"] { background:#fff; }
.ctf-hero { background:linear-gradient(135deg,#312e81 0%,#4f46e5 55%,#6366f1 100%); color:#fff; border-radius:18px;
            padding:38px 40px 34px; margin-bottom:22px; box-shadow:0 10px 30px rgba(79,70,229,.25); }
.ctf-hero h1 { color:#fff; font-size:2.2rem; margin:0 0 10px; line-height:1.15; padding:0; }
.ctf-hero p { color:#e0e7ff; font-size:1.06rem; margin:0; max-width:760px; }
.ctf-kicker { display:inline-block; font-size:.75rem; font-weight:700; letter-spacing:.08em; text-transform:uppercase;
              background:rgba(255,255,255,.16); padding:4px 10px; border-radius:999px; margin-bottom:14px; }
.ctf-page-head { margin: 0 0 18px; }
.ctf-page-head .ctf-step { color:var(--ctf-brand); font-weight:700; font-size:.78rem; letter-spacing:.08em; text-transform:uppercase; }
.ctf-page-head h2 { margin:2px 0 4px; padding:0; font-size:1.75rem; }
.ctf-page-head p { color:var(--ctf-muted); margin:0; }
.ctf-card { background:#fff; border:1px solid var(--ctf-line); border-radius:14px; padding:18px 20px; min-height:232px; margin-bottom:10px;
            box-shadow:0 1px 2px rgba(15,23,42,.04); }
.ctf-card h4 { margin:8px 0 6px; padding:0; font-size:1.02rem; }
.ctf-card p { color:var(--ctf-muted); font-size:.92rem; margin:0; }
.ctf-num { display:inline-flex; width:28px; height:28px; border-radius:8px; align-items:center; justify-content:center;
           background:var(--ctf-brand-soft); color:var(--ctf-brand); font-weight:700; font-size:.9rem; }
.ctf-pill { display:inline-block; padding:2px 10px; border-radius:999px; font-size:.78rem; font-weight:600; margin:0 6px 6px 0;
            background:#f1f5f9; color:#334155; border:1px solid #e2e8f0; }
.ctf-pill.good { background:var(--ctf-good-bg); color:var(--ctf-good); border-color:#bfe6cf; }
.ctf-pill.bad { background:var(--ctf-bad-bg); color:var(--ctf-bad); border-color:#f6c9c4; }
.ctf-pill.warn { background:var(--ctf-warn-bg); color:var(--ctf-warn); border-color:#f3dd9b; }
.ctf-pill.brand { background:var(--ctf-brand-soft); color:var(--ctf-brand); border-color:#c7d2fe; }
.ctf-check { display:flex; gap:12px; align-items:flex-start; padding:10px 2px; border-bottom:1px solid #f1f3f8; }
.ctf-check:last-child { border-bottom:none; }
.ctf-check .ic { flex:0 0 24px; height:24px; border-radius:50%; display:flex; align-items:center; justify-content:center;
                 font-size:.8rem; font-weight:700; }
.ctf-check .ic.ok { background:var(--ctf-good-bg); color:var(--ctf-good); }
.ctf-check .ic.no { background:var(--ctf-bad-bg); color:var(--ctf-bad); }
.ctf-check .t { font-weight:600; color:var(--ctf-ink); font-size:.94rem; }
.ctf-check .d { color:var(--ctf-muted); font-size:.86rem; word-break:break-word; }
.ctf-stepper { display:flex; gap:8px; margin:6px 0 16px; flex-wrap:wrap; }
.ctf-stepper .s { flex:1; min-width:120px; border-radius:10px; padding:10px 12px; border:1px solid var(--ctf-line); background:#fff;
                  font-size:.88rem; font-weight:600; color:var(--ctf-muted); }
.ctf-stepper .s small { display:block; font-weight:500; font-size:.75rem; margin-top:2px; }
.ctf-stepper .s.done { border-color:#bfe6cf; background:var(--ctf-good-bg); color:var(--ctf-good); }
.ctf-stepper .s.active { border-color:#c7d2fe; background:var(--ctf-brand-soft); color:var(--ctf-brand); box-shadow:0 0 0 3px rgba(79,70,229,.12); }
.ctf-stepper .s.failed { border-color:#f6c9c4; background:var(--ctf-bad-bg); color:var(--ctf-bad); }
.ctf-kv { display:grid; grid-template-columns: 130px 1fr; row-gap:8px; font-size:.9rem; }
.ctf-kv .k { color:var(--ctf-muted); }
.ctf-kv .v { color:var(--ctf-ink); font-weight:600; word-break:break-all; }
.ctf-proof { border-radius:12px; padding:14px; border:1px solid var(--ctf-line); background:#fff; height:100%; }
.ctf-proof .lbl { font-size:.75rem; font-weight:700; text-transform:uppercase; letter-spacing:.05em; color:var(--ctf-muted); }
.ctf-proof .res { font-size:1.25rem; font-weight:800; margin:4px 0; }
.ctf-proof.ok { border-color:#bfe6cf; } .ctf-proof.ok .res { color:var(--ctf-good); }
.ctf-proof.no { border-color:#f6c9c4; } .ctf-proof.no .res { color:var(--ctf-bad); }
.ctf-proof .d { color:var(--ctf-muted); font-size:.84rem; word-break:break-word; }
.ctf-footer { color:var(--ctf-muted); font-size:.8rem; text-align:center; margin-top:40px; padding-top:16px; border-top:1px solid var(--ctf-line); }
section[data-testid="stSidebar"] { background:#fff; border-right:1px solid var(--ctf-line); }
section[data-testid="stSidebar"] h2 { font-size:1.05rem; }
</style>
"""


def _page_head(step: str, title: str, subtitle: str) -> None:
    st.markdown(
        f'<div class="ctf-page-head"><div class="ctf-step">{_esc(step)}</div><h2>{_esc(title)}</h2><p>{_esc(subtitle)}</p></div>',
        unsafe_allow_html=True,
    )


def _pill(text: str, kind: str = "") -> str:
    return f'<span class="ctf-pill {kind}">{_esc(text)}</span>'


def _footer() -> None:
    st.markdown(
        '<div class="ctf-footer">coding-task-factory · every task passes 3 validation gates, flakiness, mutation and interface checks</div>',
        unsafe_allow_html=True,
    )


# ----------------------------------------------------------------------------- shared context
class Ctx:
    """Settings, environment and current selections, computed once per run."""

    def __init__(self) -> None:
        service.load_local_env()
        self.profile = current_profile()
        try:
            self.settings = load_settings(ROOT / self.profile)
        except Exception as exc:  # broken/missing profile: fall back to the default one
            st.session_state["_profile_error"] = f"{self.profile}: {exc}"
            self.profile = st.session_state["opt_profile"] = DEFAULT_PROFILE
            self.settings = load_settings(ROOT / DEFAULT_PROFILE)
        self.read_only = is_read_only()
        self.env = _env_check(self.settings)
        self.r_dir = ROOT / self.settings.results_dir
        self.l_dir = ROOT / self.settings.logs_dir
        self.t_dir = ROOT / self.settings.tasks_dir

    @property
    def provider(self) -> str:
        return _opt("provider", self._default_provider())

    @property
    def tracks(self) -> List[str]:
        """Tracks this profile allows (the hackathon profile is feature work only: Track A)."""
        return [t for t in ("A", "B") if t in self.settings.generation.tracks] or ["A"]

    @property
    def track_options(self) -> List[str]:
        return ["both", "A", "B"] if self.tracks == ["A", "B"] else list(self.tracks)

    @property
    def stages(self) -> List[tuple]:
        return JOB_STAGES + ([HARBOR_STAGE] if self.settings.harbor.enabled else [])

    @property
    def model(self) -> str:
        return _opt("model", self._default_model(self.provider))

    @property
    def repo_spec(self) -> str:
        return _opt("repo_spec", default_repo(self.settings))

    @property
    def repo_ref(self) -> Optional[str]:
        return _opt("repo_ref", "") or None

    @property
    def sandbox_mode(self) -> str:
        return _opt("sandbox_mode", "local")

    def _default_provider(self) -> str:
        avail = [p for p, ok in self.env["provider_keys"].items() if ok]
        if self.settings.llm.provider == "mock" and avail:
            return avail[0]
        return self.settings.llm.provider

    def _default_model(self, provider: str) -> str:
        if provider == "mock":
            return "mock"
        if provider == self.settings.llm.provider and self.settings.llm.model:
            return self.settings.llm.model
        return DEFAULT_MODELS.get(provider, "")

    def api_key(self, provider: Optional[str] = None) -> Optional[str]:
        prov = provider or self.provider
        if prov == "mock":
            return None
        return st.session_state.get("api_key") or os.environ.get(api_key_env(prov)) or None

    def has_key(self, provider: Optional[str] = None) -> bool:
        prov = provider or self.provider
        return prov == "mock" or bool(self.api_key(prov))

    def sandbox_settings(self):
        cfg = self.settings.model_copy(deep=True)
        cfg.sandbox.mode = self.sandbox_mode
        return cfg


@st.cache_data(ttl=120, show_spinner=False)
def _env_check_cached(_settings_key: str, _keys_sig: str) -> Dict[str, Any]:
    return service.environment_check(load_settings(), check_docker=False)


@st.cache_resource
def _docker_probe(image: str) -> Dict[str, Any]:
    """Probe Docker once per server process in a background thread, so a slow daemon never blocks a page."""
    state: Dict[str, Any] = {"done": False, "ok": False}

    def _run() -> None:
        try:
            state["ok"] = bool(docker_available(image))
        finally:
            state["done"] = True

    threading.Thread(target=_run, daemon=True, name="docker-probe").start()
    return state


def _env_check(settings) -> Dict[str, Any]:
    sig = ",".join(sorted(api_key_env(p) for p in PROVIDERS if os.environ.get(api_key_env(p))))
    env = dict(_env_check_cached(str(ROOT), sig))
    probe = _docker_probe(settings.sandbox.image)
    env["docker_checked"] = probe["done"]
    env["docker_available"] = probe["ok"] if probe["done"] else False
    return env


# ----------------------------------------------------------------------------- sidebar
def _render_sidebar(ctx: Ctx) -> None:
    sb = st.sidebar
    sb.markdown("## 🎯 Profile")
    profiles = service.list_profiles()
    if ctx.profile not in profiles:
        profiles = [ctx.profile, *profiles]

    def _on_profile() -> None:
        new = st.session_state["w_profile"]
        data = _prefs_data()
        old = current_profile()
        data.setdefault("profiles", {})[old] = {k: st.session_state[f"opt_{k}"] for k in PREF_KEYS if f"opt_{k}" in st.session_state}
        st.session_state["opt_profile"] = new
        _apply_profile_prefs(new, data)
        st.session_state.pop("preflight", None)
        st.session_state.pop("proof_result", None)

    if "w_profile" not in st.session_state:
        st.session_state["w_profile"] = ctx.profile
    sb.selectbox("Settings profile", profiles, key="w_profile", on_change=_on_profile, format_func=profile_label,
                 help="config/*.yaml. Each profile has its own repository, tracks, output folders and saved choices.")
    if st.session_state.get("_profile_error"):
        sb.error(st.session_state.pop("_profile_error"))
    flags = [f"tracks {'+'.join(ctx.tracks)}", f"{ctx.settings.generation.n_per_track} per track"]
    if ctx.settings.harbor.enabled:
        flags.append("Harbor export")
    sb.caption(" · ".join(flags) + f" · output → `{Path(ctx.settings.tasks_dir).as_posix()}`")

    sb.markdown("## ⚙️ Model provider")
    if ctx.read_only:
        sb.warning("Read-only mode (FACTORY_READ_ONLY=1): generation and benchmarking are disabled.")
    else:
        def _on_provider() -> None:
            prov = st.session_state["w_provider"]
            st.session_state["opt_provider"] = prov
            st.session_state["opt_model"] = st.session_state["w_model"] = ctx._default_model(prov)

        if "w_provider" not in st.session_state:
            st.session_state["w_provider"] = ctx.provider
        provider = sb.selectbox(
            "LLM provider", PROVIDERS, key="w_provider", on_change=_on_provider,
            format_func=provider_label,
        )
        st.session_state["opt_provider"] = provider

        if provider == "mock":
            st.session_state["opt_model"] = "mock"
            sb.info("Offline mode: canned, deterministic tasks. No API key needed. Perfect for a first run.")
        else:
            _widget("model", ctx._default_model(provider), sb.text_input, "Model")
            avail_models = st.session_state.get(f"models_{provider}")
            if ctx.has_key(provider):
                sb.markdown(_pill(f"{api_key_env(provider)} active", "good"), unsafe_allow_html=True)
                if sb.button("Load available models", width="stretch"):
                    try:
                        st.session_state[f"models_{provider}"] = list_provider_models(provider)
                        st.rerun()
                    except LLMError as exc:
                        sb.error(str(exc))
            else:
                sb.markdown(_pill(f"{api_key_env(provider)} missing", "warn"), unsafe_allow_html=True)
            if avail_models:
                cur = ctx.model

                def _pick_model() -> None:
                    st.session_state["opt_model"] = st.session_state["w_model"] = st.session_state["w_model_pick"]

                sb.selectbox("Pick a model", avail_models, index=avail_models.index(cur) if cur in avail_models else None,
                             key="w_model_pick", on_change=_pick_model, placeholder="Choose from the provider's list")

            with sb.expander("API key", expanded=not ctx.has_key(provider)):
                new_key = st.text_input(
                    f"{provider.upper()} API key", type="password", placeholder="Paste key", key=f"key_input_{provider}",
                    help="Saved to the git-ignored .env file so it survives restarts.",
                )
                c_save, c_clr = st.columns(2)
                if c_save.button("Save", width="stretch", type="primary", disabled=not new_key.strip()):
                    service.save_provider_key(provider, new_key.strip(), persist_env=True)
                    st.session_state["api_key"] = new_key.strip()
                    _env_check_cached.clear()
                    st.toast("API key saved")
                    st.rerun()
                if c_clr.button("Remove", width="stretch", disabled=not ctx.has_key(provider)):
                    service.save_provider_key(provider, "", persist_env=True)
                    _remove_env_key(provider)
                    st.session_state.pop("api_key", None)
                    _env_check_cached.clear()
                    st.rerun()

        sb.markdown("## 🧪 Sandbox")
        env = ctx.env
        sb_opts = ["local", "auto", "docker"] if env["docker_available"] else ["local", "auto"]
        _widget(
            "sandbox_mode", "local", sb.selectbox, "Sandbox mode", sb_opts,
            help="local: temp copy + subprocess (fast). docker: isolated container with --network none (safer, slower on Windows).",
        )
        _widget(
            "val_speed", "Fast", sb.radio, "Validation depth", ["Fast", "Standard"], horizontal=True,
            help=(f"Fast: {ctx.settings.validation.fast_flaky_runs} flakiness runs, {ctx.settings.validation.fast_mutation_count} mutants per task. "
                  f"Standard: {ctx.settings.validation.flaky_runs} flakiness runs, {ctx.settings.validation.mutation_count} mutants (config/settings.yaml)."),
        )

    env = ctx.env
    sb.markdown("## 🖥️ Environment")
    rows = [
        ("Python", env["python_version"], "good"),
        ("Git", "available" if env["git_available"] else "missing", "good" if env["git_available"] else "bad"),
        ("Docker", "checking..." if not env.get("docker_checked", True) else ("ready" if env["docker_available"] else "not available"),
         "" if not env.get("docker_checked", True) else ("good" if env["docker_available"] else "warn")),
        ("Disk free", f"{env['disk_free_gb']} GB", ""),
    ]
    sb.markdown(
        '<div class="ctf-kv">' + "".join(f'<div class="k">{_esc(k)}</div><div class="v">{_pill(v, kind)}</div>' for k, v, kind in rows) + "</div>",
        unsafe_allow_html=True,
    )
    saved = [k for k, v in env["provider_keys"].items() if v]
    sb.caption(f"Saved API keys: {', '.join(saved) if saved else 'none'}")


def _remove_env_key(provider: str) -> None:
    """Also drop the key line from .env (save_provider_key with '' only clears os.environ)."""
    env_path = ROOT / ".env"
    var = api_key_env(provider)
    if env_path.exists():
        lines = [ln for ln in env_path.read_text(encoding="utf-8").splitlines() if not ln.strip().startswith(f"{var}=")]
        env_path.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8", newline="\n")


# ----------------------------------------------------------------------------- data loaders
def _bank_summary(ctx: Ctx) -> Dict[str, Any]:
    rows = service.list_tasks(settings=ctx.settings) if ctx.t_dir.exists() else []
    records = load_generation(ctx.r_dir)
    counts = funnel_counts(records) if records else {}
    scores = [r["mutation_score"] for r in rows if r["mutation_score"] is not None]
    ev = _load_eval(ctx)
    best = max(((k, v["pass_at_1"]) for k, v in ev.get("models", {}).items()), key=lambda kv: kv[1], default=None) if ev else None
    return {"rows": rows, "records": records, "counts": counts, "scores": scores, "eval": ev, "best": best}


def _load_eval(ctx: Ctx) -> Dict[str, Any]:
    p = ctx.r_dir / "eval.json"
    try:
        return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
    except (OSError, json.JSONDecodeError):
        return {}


def _latest_job() -> Optional[Dict[str, Any]]:
    jid = st.session_state.get("job_id")
    if not jid:
        jobs = service.list_jobs()
        if not jobs:
            return None
        jid = jobs[-1]["job_id"]
        st.session_state["job_id"] = jid
    try:
        return service.get_job(jid)
    except KeyError:
        st.session_state.pop("job_id", None)
        return None


# ----------------------------------------------------------------------------- charts
def _hbar(data: List[Dict[str, Any]], label: str, value: str, title_value: str, fmt: str = "d", domain_max: Optional[float] = None):
    base = alt.Chart(alt.Data(values=data))
    x = alt.X(f"{value}:Q", title=title_value, scale=alt.Scale(domain=[0, domain_max]) if domain_max else alt.Undefined,
              axis=alt.Axis(grid=True, gridColor="#eef0f6", tickCount=5, domain=False, format=fmt if fmt != "d" else alt.Undefined))
    y = alt.Y(f"{label}:N", sort=None, title=None, axis=alt.Axis(labelLimit=220, domain=False, ticks=False, labelColor="#334155"))
    tooltip = [alt.Tooltip(f"{label}:N", title="Stage" if title_value == "Candidates" else "Model"),
               alt.Tooltip(f"{value}:Q", title=title_value, format=fmt if fmt != "d" else "d")]
    bars = base.mark_bar(color=SERIES_COLOR, cornerRadiusEnd=4, height={"band": 0.62}).encode(x=x, y=y, tooltip=tooltip)
    text = base.mark_text(align="left", dx=6, color="#334155", fontWeight=600).encode(
        x=f"{value}:Q", y=alt.Y(f"{label}:N", sort=None), text=alt.Text(f"{value}:Q", format=fmt if fmt != "d" else "d"),
    )
    return (bars + text).properties(height=max(150, 38 * len(data))).configure_view(stroke=None).configure_axis(labelFontSize=12, titleFontSize=12, titleColor="#64748b")


# ============================================================================= pages
def page_overview() -> None:
    ctx: Ctx = st.session_state["_ctx"]
    st.markdown(
        """<div class="ctf-hero"><span class="ctf-kicker">Coding Task Factory</span>
        <h1>Turn any Python repository into validated, benchmark-ready coding tasks</h1>
        <p>Point it at a GitHub URL or local repo. It generates feature and bug-fix tasks, proves each one with
        sandboxed tests (base fails → patch passes → nothing else breaks), and benchmarks models on them.</p></div>""",
        unsafe_allow_html=True,
    )
    summary = _bank_summary(ctx)
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Validated tasks", len(summary["rows"]))
    c2.metric("Candidates tried", summary["counts"].get("generated", "–") if summary["counts"] else "–")
    c3.metric("Avg mutation score", f"{sum(summary['scores']) / len(summary['scores']):.2f}" if summary["scores"] else "–")
    c4.metric("Best Pass@1", f"{summary['best'][1]:.0%}" if summary["best"] else "–", help=summary["best"][0] if summary["best"] else None)

    st.write("")
    st.markdown("#### How it works")
    steps = [
        ("1", "Connect a repository", "Paste a GitHub URL or pick a sample. Preflight checks size, Python files, dependencies and the baseline test suite.", "repo"),
        ("2", "Generate & validate", "An LLM (or the offline mock) drafts tasks. Each one must pass 3 gates, flakiness and mutation checks, or it is repaired / discarded.", "generate"),
        ("3", "Review saved tasks", "Browse instructions, reference patches and hidden tests. Re-run the 4-step validation proof on any task.", "tasks"),
        ("4", "Benchmark & publish", "Measure Pass@1 for one or more models, then download the report and task bundle or publish to GitHub Pages.", "results"),
    ]
    pages = st.session_state["_pages"]
    cols = st.columns(4)
    for col, (num, title, body, target) in zip(cols, steps):
        with col:
            st.markdown(f'<div class="ctf-card"><span class="ctf-num">{num}</span><h4>{_esc(title)}</h4><p>{_esc(body)}</p></div>', unsafe_allow_html=True)
            if target in pages and st.button("Open →", key=f"ov_{target}", width="stretch"):
                st.switch_page(pages[target])

    job = _latest_job()
    if job is not None:
        st.write("")
        st.markdown("#### Latest generation job")
        kind = {"completed": "good", "failed": "bad", "cancelled": "warn", "running": "brand"}.get(job["status"], "")
        st.markdown(_pill(job["status"].upper(), kind) + f" <span style='color:#64748b'>{_esc(job.get('detail') or '')}</span>", unsafe_allow_html=True)
    _footer()


# ----------------------------------------------------------------------------- Step 1: repository + preflight
def page_repo() -> None:
    ctx: Ctx = st.session_state["_ctx"]
    _page_head("Step 1 of 4", "Repository setup", "Choose the codebase to mine for tasks and run preflight checks before generating.")

    left, right = st.columns([3, 2], gap="large")
    with left:
        with st.container(border=True):
            st.markdown("**Source repository**")

            def _reset_preflight() -> None:
                st.session_state.pop("preflight", None)

            _widget(
                "repo_spec", default_repo(ctx.settings), st.text_input,
                "GitHub URL or local path", placeholder="https://github.com/owner/repo  or  path/to/local/repo",
                _after=_reset_preflight,
            )
            _widget("repo_ref", "", st.text_input, "Branch, tag or commit (optional)", placeholder="main", _after=_reset_preflight)
            samples = service.local_repos()
            def _pick(path: str) -> None:  # runs before widgets are drawn, so their state may be set
                st.session_state["opt_repo_spec"] = st.session_state["w_repo_spec"] = path
                st.session_state["opt_repo_ref"] = st.session_state["w_repo_ref"] = ""
                _reset_preflight()

            if samples:
                st.caption("Local example repositories (found in repos/)")
                qcols = st.columns(min(4, len(samples)))
                for i, repo in enumerate(samples):
                    qcols[i % len(qcols)].button(repo["name"], width="stretch", key=f"quick_{repo['path']}",
                                                 on_click=_pick, args=(repo["path"],))

            st.write("")
            if st.button("Run preflight checks", type="primary", width="stretch", disabled=ctx.read_only):
                with st.status("Running preflight...", expanded=True) as status:
                    st.write("Resolving repository (cloning if it is a URL)...")
                    st.write("Installing dependencies into an isolated venv (if any) and running the baseline test suite...")
                    try:
                        pre = service.run_preflight(ctx.repo_spec, ref=ctx.repo_ref, settings=ctx.sandbox_settings())
                        st.session_state["preflight"] = {"spec": ctx.repo_spec, "ref": ctx.repo_ref, "result": pre}
                        status.update(label="Preflight passed" if pre.ok else "Preflight found problems",
                                      state="complete" if pre.ok else "error", expanded=False)
                    except Exception as exc:  # surface any unexpected failure instead of a stack trace
                        st.session_state["preflight"] = {"spec": ctx.repo_spec, "ref": ctx.repo_ref, "error": str(exc)}
                        status.update(label="Preflight failed", state="error", expanded=False)

    with right:
        with st.container(border=True):
            st.markdown("**What preflight checks**")
            st.markdown(
                "- Repository resolves (clone with hooks disabled, size limit)\n"
                "- It contains Python code and a test suite\n"
                "- Dependencies install into an isolated venv\n"
                "- The existing tests pass (baseline)\n"
                "- At least one module is usable for task generation"
            )

    pre_state = st.session_state.get("preflight")
    if pre_state and pre_state.get("spec") == ctx.repo_spec:
        st.write("")
        with st.container(border=True):
            if "error" in pre_state:
                st.error(f"Preflight could not run: {pre_state['error']}")
            else:
                pre = pre_state["result"]
                head = st.columns([3, 1])
                head[0].markdown(f"**Preflight results** · `{_esc(pre.repo)}`")
                head[1].markdown(
                    "<div style='text-align:right'>" + (_pill("READY", "good") if pre.ok else _pill("NOT READY", "bad")) + "</div>",
                    unsafe_allow_html=True,
                )
                items = "".join(
                    f'<div class="ctf-check"><div class="ic {"ok" if c.passed else "no"}">{"✓" if c.passed else "✕"}</div>'
                    f'<div><div class="t">{_esc(c.name.replace("_", " ").capitalize())}</div><div class="d">{_esc(c.detail)}</div></div></div>'
                    for c in pre.checks
                )
                st.markdown(items, unsafe_allow_html=True)
                if pre.ok:
                    st.success(f"Repository is ready: {pre.usable_modules} usable module(s) found.")
                    if st.button("Continue to Generate →", type="primary"):
                        st.switch_page(st.session_state["_pages"]["generate"])
                else:
                    st.warning("Fix the failing checks above (or choose another repository) before generating tasks.")
    _footer()


# ----------------------------------------------------------------------------- Step 2: generate
def page_generate() -> None:
    ctx: Ctx = st.session_state["_ctx"]
    _page_head("Step 2 of 4", "Generate & validate tasks", "Configure the run, then watch candidates move through the validation gates.")

    job = _latest_job()
    running = job is not None and job["status"] == "running"
    pre_state = st.session_state.get("preflight")
    pre_ok = bool(pre_state and pre_state.get("spec") == ctx.repo_spec and "result" in pre_state and pre_state["result"].ok)

    left, right = st.columns([3, 2], gap="large")
    with left:
        with st.container(border=True):
            st.markdown("**Run configuration**")
            a, b = st.columns(2)
            with a:
                opts = ctx.track_options
                if _opt("track", opts[0]) not in opts:  # stale choice from another profile
                    st.session_state["opt_track"] = st.session_state["w_track"] = opts[0]
                track = _widget(
                    "track", opts[0], st.selectbox, "Task tracks", opts,
                    format_func=lambda t: TRACK_LABELS[t], disabled=running or len(opts) == 1,
                    help=None if len(opts) > 1 else f"This profile allows Track {opts[0]} only.",
                )
                n = _widget("n_per_track", int(ctx.settings.generation.n_per_track), st.number_input, "Tasks per track", min_value=1, max_value=50, disabled=running)
            with b:
                if "B" in ctx.tracks:
                    _widget(
                        "track_b_mode", ctx.settings.generation.track_b_mode, st.selectbox, "Bug injection (Track B)", ["mixed", "ast", "llm"],
                        format_func=lambda m: {"mixed": "Mixed (AST + LLM)", "ast": "AST mutations", "llm": "LLM-written bugs"}[m],
                        disabled=running or track == "A",
                    )
                _widget("seed", int(ctx.settings.seed), st.number_input, "Seed", min_value=0, max_value=999999, disabled=running,
                        help="Same seed + same repo = same tasks.")
            _widget("clean_bank", True, st.toggle, "Start fresh (clear previous tasks & results)", disabled=running,
                    help="Recommended when switching repositories. Otherwise new tasks are added to the existing bank.")

    with right:
        with st.container(border=True):
            st.markdown("**Summary**")
            n_tracks = 2 if track == "both" else 1
            gen = ctx.settings.generation
            first_round = max(int(n), int(round(int(n) * max(1.0, gen.oversample))))
            cand_txt = f"{int(n) * n_tracks}" if first_round == int(n) and gen.max_rounds <= 1 else (
                f"{int(n) * n_tracks} wanted · ~{first_round} generated, up to {gen.max_rounds} round(s)")
            kv = [
                ("Profile", profile_label(ctx.profile)),
                ("Repository", ctx.repo_spec + (f" @ {ctx.repo_ref}" if ctx.repo_ref else "")),
                ("Preflight", "passed" if pre_ok else "will run automatically"),
                ("Model", f"{ctx.provider} / {ctx.model}"),
                ("Sandbox", f"{ctx.sandbox_mode} · {_opt('val_speed', 'Fast').lower()} validation"),
                ("Tasks", cand_txt),
            ] + ([("Harbor", "export + nop/oracle check" if ctx.settings.harbor.run_validation else "export packages")]
                 if ctx.settings.harbor.enabled else [])
            st.markdown('<div class="ctf-kv">' + "".join(f'<div class="k">{_esc(k)}</div><div class="v">{_esc(v)}</div>' for k, v in kv) + "</div>",
                        unsafe_allow_html=True)
            st.write("")
            if not ctx.has_key():
                st.warning(f"No API key for **{ctx.provider}**. Add it in the sidebar, or switch to *Mock* for an offline run.")
            if st.button("🚀 Generate tasks", type="primary", width="stretch", disabled=running or not ctx.has_key()):
                _start_job(ctx)
            if not pre_ok:
                if st.button("Run preflight first", width="stretch"):
                    st.switch_page(st.session_state["_pages"]["repo"])

    st.write("")
    _job_panel(running)
    _footer()


def _start_job(ctx: Ctx) -> None:
    fast = _opt("val_speed", "Fast") == "Fast"
    try:
        jid = service.start_generation({
            "repo": ctx.repo_spec,
            "ref": ctx.repo_ref,
            "provider": ctx.provider,
            "model": ctx.model if ctx.provider != "mock" else None,
            "api_key": ctx.api_key(),
            "sandbox_mode": ctx.sandbox_mode,
            "flaky_runs": ctx.settings.validation.fast_flaky_runs if fast else ctx.settings.validation.flaky_runs,
            "mutation_count": ctx.settings.validation.fast_mutation_count if fast else ctx.settings.validation.mutation_count,
            "config": ctx.profile,
            "n": int(_opt("n_per_track", ctx.settings.generation.n_per_track)),
            "track": _opt("track", ctx.track_options[0]),
            "track_b_mode": _opt("track_b_mode", ctx.settings.generation.track_b_mode),
            "seed": int(_opt("seed", ctx.settings.seed)),
            "clean_bank": bool(_opt("clean_bank", True)),
        })
        st.session_state["job_id"] = jid
        st.rerun()
    except RuntimeError as exc:
        st.error(str(exc))


def _stepper_html(job: Dict[str, Any], stages: Optional[List[tuple]] = None) -> str:
    stages = stages or JOB_STAGES
    order = [s for s, _ in stages]
    status, stage = job["status"], job["stage"]
    cur = order.index(stage) if stage in order else (len(order) if status == "completed" else 0)
    cells = []
    for i, (key, label) in enumerate(stages):
        if status == "completed" or i < cur:
            cls, sub = "done", "done"
        elif i == cur and status == "running":
            cls, sub = "active", "in progress"
        elif i == cur and status in ("failed", "cancelled"):
            cls, sub = "failed", status
        else:
            cls, sub = "", "waiting"
        cells.append(f'<div class="s {cls}">{i + 1}. {label}<small>{sub}</small></div>')
    return '<div class="ctf-stepper">' + "".join(cells) + "</div>"


def _job_panel(running: bool) -> None:
    @st.fragment(run_every=1.0 if running else None)
    def _panel() -> None:
        job = _latest_job()
        if job is None:
            with st.container(border=True):
                st.markdown("**Progress**")
                st.caption("No job yet. Configure the run above and click **Generate tasks**.")
            return
        status = job["status"]
        if running and status != "running":
            st.rerun()  # job just finished: refresh the whole page (buttons, summaries)

        with st.container(border=True):
            head = st.columns([4, 1])
            head[0].markdown("**Progress**")
            if status == "running" and head[1].button("Cancel", width="stretch"):
                service.cancel_job(job["job_id"])
            ctx_stages = st.session_state["_ctx"].stages if "_ctx" in st.session_state else JOB_STAGES
            st.markdown(_stepper_html(job, ctx_stages), unsafe_allow_html=True)

            cur_t, tot_t = job.get("completed_tasks", 0), job.get("total_tasks", 0)
            m1, m2, m3, m4 = st.columns(4)
            m1.metric("Status", status.capitalize())
            m2.metric("Validated", f"{cur_t} / {tot_t}" if tot_t and job["stage"] in ("validate", "report", "save", "harbor") else "–")
            m3.metric("Elapsed", _fmt_duration(job.get("elapsed_sec")))
            m4.metric("Remaining", _fmt_duration(job.get("eta_sec")) if status == "running" else "–")
            st.progress(min(1.0, float(job["progress"])), text=job.get("detail") or job["stage"])

            if status == "completed":
                fun = (job.get("result") or {}).get("funnel", {})
                st.success(f"Done in {_fmt_duration(job.get('elapsed_sec'))}: **{fun.get('saved', 0)} of {fun.get('generated', 0)}** candidates passed every check and were saved.")
                hb = (job.get("result") or {}).get("harbor") or {}
                if hb.get("packages"):
                    val = hb.get("validation") or []
                    ok = sum(1 for r in val if r.get("valid"))
                    msg = f"Harbor: {len(hb['packages'])} package(s) written to `{hb.get('out_dir')}`"
                    msg += f" · nop/oracle check: **{ok}/{len(val)} valid**" if val else " (validation not run)"
                    (st.info if not val or ok == len(val) else st.warning)(msg)
                c1, c2, _ = st.columns([1, 1, 2])
                if c1.button("Review tasks →", type="primary", width="stretch"):
                    st.switch_page(st.session_state["_pages"]["tasks"])
                if c2.button("See results →", width="stretch"):
                    st.switch_page(st.session_state["_pages"]["results"])
            elif status == "failed":
                st.error(f"Job failed: {job.get('error')}")
            elif status == "cancelled":
                st.warning("Job was cancelled.")

            with st.expander("Live log", expanded=status == "failed"):
                st.code("\n".join(job["log_lines"][-60:]) or "Waiting for output...", language="text")

    _panel()


# ----------------------------------------------------------------------------- Step 3: saved tasks
def page_tasks() -> None:
    ctx: Ctx = st.session_state["_ctx"]
    _page_head("Step 3 of 4", "Saved tasks", "Every task here passed all validation gates. Inspect it, or re-run the proof live.")
    rows = service.list_tasks(settings=ctx.settings) if ctx.t_dir.exists() else []
    if not rows:
        st.info("No saved tasks yet. Generate some first.")
        if not ctx.read_only and st.button("Go to Generate →", type="primary"):
            st.switch_page(st.session_state["_pages"]["generate"])
        _footer()
        return

    with st.container(border=True):
        f1, f2, f3 = st.columns([1, 1, 2])
        tracks = sorted({r["track"] for r in rows})
        diffs = [d for d in ("easy", "medium", "hard") if d in {r["difficulty"] for r in rows}]
        track_f = f1.multiselect("Track", tracks, default=tracks)
        diff_f = f2.multiselect("Difficulty", diffs, default=diffs)
        query = f3.text_input("Search", placeholder="task id, category or file...")
        q = query.strip().lower()
        filtered = [
            r for r in rows
            if r["track"] in track_f and r["difficulty"] in diff_f
            and (not q or q in r["task_id"].lower() or q in r["category"].lower() or any(q in f.lower() for f in r["target_files"]))
        ]
        table = [{
            "Task": r["task_id"], "Track": r["track"], "Category": r["category"], "Difficulty": r["difficulty"],
            "Files": ", ".join(r["target_files"]), "Mutation": r["mutation_score"], "Repairs": r["repair_attempts"],
            "Gates": "✓" if r["gates_passed"] else "✕",
        } for r in filtered]
        st.dataframe(
            table, width="stretch", hide_index=True, height=min(420, 38 + 35 * max(1, len(table))),
            column_config={"Mutation": st.column_config.ProgressColumn("Mutation score", min_value=0.0, max_value=1.0, format="%.2f")},
        )
        st.caption(f"{len(filtered)} of {len(rows)} tasks")

    if not filtered:
        _footer()
        return

    ids = [r["task_id"] for r in filtered]
    if st.session_state.get("opt_task") not in ids:
        st.session_state["opt_task"] = ids[0]
    chosen = st.selectbox("Inspect task", ids, index=ids.index(st.session_state["opt_task"]))
    st.session_state["opt_task"] = chosen
    det = service.load_task_details(chosen, settings=ctx.settings)
    meta = det["metadata"]
    val = meta.get("validation", {})

    with st.container(border=True):
        st.markdown(f"### {chosen}")
        diff_kind = {"easy": "good", "medium": "warn", "hard": "bad"}.get(meta.get("difficulty"), "")
        pills = [
            _pill(f"Track {meta.get('track')}", "brand"), _pill(meta.get("category", ""), ""), _pill(meta.get("difficulty", ""), diff_kind),
            _pill("Gates 1-3 passed", "good") if val.get("gate_1_base_fail") and val.get("gate_2_patch_pass") and val.get("gate_3_regression_pass") else _pill("Gates incomplete", "bad"),
            _pill("Not flaky", "good") if val.get("flaky_runs_identical") else _pill("Flaky", "bad"),
        ]
        if val.get("mutation_score") is not None:
            pills.append(_pill(f"Mutation {val['mutation_score']:.2f}", "good" if val["mutation_score"] >= 0.5 else "warn"))
        st.markdown("".join(pills), unsafe_allow_html=True)

        t_ins, t_patch, t_test, t_meta, t_proof = st.tabs(["📄 Instruction", "🩹 Solution patch", "🧪 Hidden tests", "🗂️ Metadata", "✅ Validation proof"])
        with t_ins:
            st.markdown(det["instruction"])
        with t_patch:
            st.code(det["solution_patch"], language="diff")
            if det.get("bug_patch"):
                with st.expander("Injected bug (starting state)"):
                    st.code(det["bug_patch"], language="diff")
        with t_test:
            st.code(det["test_code"], language="python")
        with t_meta:
            st.json(meta, expanded=2)
            if det.get("task_toml"):
                st.code(det["task_toml"], language="toml")
        with t_proof:
            _proof_section(ctx, chosen)
    _footer()


def _proof_section(ctx: Ctx, chosen: str) -> None:
    st.caption("Runs the task in a fresh sandbox: the tests must FAIL on the original code, PASS with the reference patch, "
               "keep the existing suite green, and FAIL again when the patch is reversed.")
    if not ctx.read_only and st.button("Run validation proof", type="primary"):
        with st.spinner(f"Running the 4-step proof on {chosen}..."):
            try:
                st.session_state["proof_result"] = service.run_demo(
                    task_id=chosen, repo_spec=ctx.repo_spec, ref=ctx.repo_ref, settings=ctx.sandbox_settings(),
                )
            except Exception as exc:
                st.session_state["proof_result"] = {"task_id": chosen, "error": str(exc)}
    proof = st.session_state.get("proof_result")
    if not proof or proof.get("task_id") != chosen:
        return
    if "error" in proof:
        st.error(f"Proof could not run: {proof['error']}  \n(Is the repository on the Repository page the one these tasks were generated from?)")
        return
    cols = st.columns(len(proof["steps"]))
    for col, step in zip(cols, proof["steps"]):
        col.markdown(
            f'<div class="ctf-proof {"ok" if step["passed"] else "no"}"><div class="lbl">{_esc(step["name"])}</div>'
            f'<div class="res">{_esc(step["label"])} {"✓" if step["passed"] else "✕"}</div><div class="d">{_esc(step["detail"])}</div></div>',
            unsafe_allow_html=True,
        )
    (st.success if proof.get("ok") else st.error)(
        f"{'Proof holds' if proof.get('ok') else 'Proof failed'} · completed in {proof['duration_sec']}s"
    )


# ----------------------------------------------------------------------------- Step 4: results & benchmark
def page_results() -> None:
    ctx: Ctx = st.session_state["_ctx"]
    _page_head("Step 4 of 4", "Results & benchmark", "How many candidates survived validation, and how well models solve the saved tasks.")
    summary = _bank_summary(ctx)
    rows, counts, records = summary["rows"], summary["counts"], summary["records"]

    if not rows and not counts:
        st.info("No results yet. Generate tasks first.")
        _footer()
        return

    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Tasks saved", f"{len(rows)}" + (f" / {counts['generated']}" if counts.get("generated") else ""))
    c2.metric("Avg mutation score", f"{sum(summary['scores']) / len(summary['scores']):.2f}" if summary["scores"] else "–")
    c3.metric("Flaky-free", "Yes" if rows and all(r["flaky_identical"] for r in rows) else "–")
    c4.metric("Repaired by healer", sum(1 for r in rows if r["repair_attempts"] > 0))

    if counts:
        st.write("")
        left, right = st.columns([1, 1], gap="large")
        with left:
            with st.container(border=True):
                st.markdown("**Validation funnel**")
                st.caption("Candidates remaining after each check")
                data = [{"stage": FUNNEL_LABELS.get(s, s), "count": int(counts.get(s, 0))} for s in FUNNEL_STAGES]
                st.altair_chart(_hbar(data, "stage", "count", "Candidates"), width="stretch")
        with right:
            with st.container(border=True):
                st.markdown("**Why candidates failed**")
                analysis = failure_analysis(records, load_repairs(ctx.l_dir))
                if analysis["by_gate"]:
                    st.dataframe(
                        [{"Check": g, "Discarded": v["final_failures"], "Repairs tried": v["repair_attempts"],
                          "Fixed": v["repaired"], "Fix rate": v["repair_rate"]} for g, v in analysis["by_gate"].items()],
                        width="stretch", hide_index=True,
                    )
                    if analysis["by_reason"]:
                        st.caption("Top reasons: " + ", ".join(f"{k} ({v})" for k, v in list(analysis["by_reason"].items())[:4]))
                else:
                    st.success("No candidate failed a gate in the last run.")

    st.write("")
    with st.container(border=True):
        st.markdown("**Benchmark (Pass@1)**")
        st.caption("Share of saved tasks a model solves on the first try: hidden tests and the existing suite must pass.")
        if not ctx.read_only:
            default_eval = f"{ctx.provider}:{ctx.model}" if ctx.provider != "mock" and ctx.has_key() else "mock-weak,mock-medium,mock-strong"
            b1, b2 = st.columns([4, 1])
            models_str = b1.text_input("Models to evaluate (comma-separated provider:model)", value=default_eval,
                                       help="Mock models (mock-weak / mock-medium / mock-strong) check the harness offline.")
            b2.markdown("<div style='height:28px'></div>", unsafe_allow_html=True)
            if b2.button("Run benchmark", type="primary", width="stretch", disabled=not rows):
                specs = [m.strip() for m in models_str.split(",") if m.strip()]
                key = ctx.api_key()
                api_keys = {ctx.provider: key} if key else None
                cfg = ctx.sandbox_settings()
                with st.spinner(f"Evaluating {len(specs)} model(s) on {len(rows)} task(s)..."):
                    try:
                        service.run_eval(specs, repo_spec=ctx.repo_spec, ref=ctx.repo_ref, settings=cfg, api_keys=api_keys, echo=lambda *_: None)
                        service.build_report(cfg)
                        st.toast("Benchmark finished")
                        st.rerun()
                    except Exception as exc:
                        st.error(f"Benchmark failed: {exc}")

        ev = summary["eval"]
        models = ev.get("models", {}) if ev else {}
        if models:
            data = [{"model": k, "pass": float(v["pass_at_1"])} for k, v in sorted(models.items(), key=lambda kv: -kv[1]["pass_at_1"])]
            st.altair_chart(_hbar(data, "model", "pass", "Pass@1", fmt=".0%", domain_max=1.0), width="stretch")
            st.dataframe(
                [{
                    "Model": k, "Kind": "mock (harness check)" if k.startswith("mock") else "real model",
                    "Pass@1": v["pass_at_1"], "Solved": f"{v['passed']}/{v['n']}",
                    "Easy": _bucket(v, "by_difficulty", "easy"), "Medium": _bucket(v, "by_difficulty", "medium"), "Hard": _bucket(v, "by_difficulty", "hard"),
                    "Failures": ", ".join(f"{a} ×{b}" for a, b in v.get("failure_types", {}).items()) or "–",
                } for k, v in models.items()],
                width="stretch", hide_index=True,
                column_config={"Pass@1": st.column_config.ProgressColumn("Pass@1", min_value=0.0, max_value=1.0, format="%.2f")},
            )
        else:
            st.caption("No benchmark run yet.")

    _harbor_section(ctx, has_rows=bool(rows))

    st.write("")
    with st.container(border=True):
        st.markdown("**Export & publish**")
        report_path = ctx.r_dir / "report.html"
        d1, d2, d3, d4 = st.columns(4)
        d1.download_button("⬇ report.html", data=report_path.read_bytes() if report_path.exists() else b"", file_name="report.html",
                           mime="text/html", width="stretch", disabled=not report_path.exists())
        has_tasks = ctx.t_dir.exists() and any(ctx.t_dir.iterdir())
        d2.download_button("⬇ tasks.zip", data=_zip_tasks_bytes(ctx.t_dir) if has_tasks else b"", file_name="tasks.zip",
                           mime="application/zip", width="stretch", disabled=not has_tasks)
        if d3.button("Export SWE-bench JSONL", width="stretch", disabled=ctx.read_only or not has_tasks):
            try:
                repo = service.resolve_repo(ctx.repo_spec, workspace_dir=ROOT / "workspace", ref=ctx.repo_ref, settings=ctx.settings.repo_source)
                out_j = export_tasks(ctx.t_dir, repo, Sandbox(mode=ctx.sandbox_mode), ROOT / "exported", layout="swebench", package_layout=ctx.settings.package_layout)
                st.success(f"Exported to {out_j}")
            except Exception as exc:
                st.error(f"Export failed: {exc}")
        if d4.button("Publish to docs/", width="stretch", disabled=ctx.read_only or not has_tasks,
                     help="Copies the static report and tasks into docs/ for GitHub Pages."):
            try:
                st.success(f"Published to {service.publish_static_report(settings=ctx.settings)}")
            except Exception as exc:
                st.error(f"Publish failed: {exc}")
        if report_path.exists():
            with st.expander("Preview full HTML report"):
                components.html(report_path.read_text(encoding="utf-8", errors="replace"), height=760, scrolling=True)
    _footer()


def _harbor_section(ctx: Ctx, has_rows: bool) -> None:
    """Harbor 0.25 packages (instruction.md, task.toml, environment/, solution/, tests/) and their nop/oracle check."""
    hcfg = ctx.settings.harbor
    out_dir = ROOT / hcfg.out_dir
    has_pkgs = out_dir.exists() and any(d.is_dir() and (d / "task.toml").exists() for d in out_dir.iterdir())
    if not hcfg.enabled and not has_pkgs:
        return
    st.write("")
    with st.container(border=True):
        st.markdown("**Harbor task packages**")
        st.caption("Each package must score reward 0.0 with the `nop` agent (tests fail on the untouched repo) and 1.0 with "
                   "`oracle` (the reference patch passes): `harbor run -p <task> -a nop|oracle -k 1 --no-delete -y`.")
        val = service.load_harbor_validation(ctx.settings)
        pkgs = sorted(d.name for d in out_dir.iterdir() if (d / "task.toml").exists()) if has_pkgs else []
        k1, k2, k3 = st.columns(3)
        k1.metric("Packages", len(pkgs))
        k2.metric("Valid (nop 0.0 / oracle 1.0)", f"{sum(1 for r in val if r.get('valid'))} / {len(val)}" if val else "–")
        k3.metric("Output", Path(hcfg.out_dir).as_posix())
        if val:
            st.dataframe(
                [{"Task": r["task_id"], "nop reward": r.get("nop_reward"), "oracle reward": r.get("oracle_reward"),
                  "Verdict": "✅ valid" if r.get("valid") else "❌ invalid"} for r in val],
                width="stretch", hide_index=True,
            )
            for r in val:
                if not r.get("valid") and r.get("log_tail"):
                    with st.expander(f"Why {r['task_id']} is invalid"):
                        st.code(r["log_tail"], language="text")
        if not ctx.read_only:
            b1, b2, b3 = st.columns(3)
            run = None
            if b1.button("Build Harbor packages", width="stretch", disabled=not has_rows):
                run = False
            if b2.button("Build + validate (nop / oracle)", type="primary", width="stretch", disabled=not has_rows,
                         help="Builds each task's Docker image and runs Harbor twice per task. Takes a few minutes."):
                run = True
            b3.download_button("⬇ harbor_tasks.zip", data=_zip_tasks_bytes(out_dir) if pkgs else b"", file_name="harbor_tasks.zip",
                               mime="application/zip", width="stretch", disabled=not pkgs)
            if run is not None:
                log: List[str] = []
                with st.spinner("Exporting Harbor packages" + (" and running nop/oracle in Docker..." if run else "...")):
                    try:
                        res = service.harbor_export(ctx.settings, repo_spec=ctx.repo_spec, ref=ctx.repo_ref,
                                                    run_validation=run, echo=log.append)
                        if run and res.get("cli") is None:
                            st.warning('Harbor CLI not found: `pip install "harbor==0.25.*"` (Python 3.12+) or set `harbor.cli` in the profile.')
                        st.session_state["harbor_log"] = log
                        st.toast(f"{len(res['packages'])} Harbor package(s) written")
                        st.rerun()
                    except Exception as exc:
                        st.error(f"Harbor export failed: {exc}")
                st.session_state["harbor_log"] = log
            log = st.session_state.get("harbor_log") or []
            if log:
                with st.expander("Last export log", expanded=False):
                    st.code("\n".join(log[-80:]), language="text")


def _bucket(v: Dict[str, Any], group: str, key: str) -> str:
    b = v.get(group, {}).get(key)
    return f"{b['passed']}/{b['n']}" if b else "–"


# ============================================================================= app
def render_app() -> None:
    st.set_page_config(page_title="Coding Task Factory", page_icon="🏭", layout="wide", initial_sidebar_state="expanded")
    st.html(CSS)
    _load_prefs()
    ctx = Ctx()
    st.session_state["_ctx"] = ctx

    pages = {"overview": st.Page(page_overview, title="Overview", icon="🏠", url_path="overview", default=True)}
    if not ctx.read_only:
        pages["repo"] = st.Page(page_repo, title="Repository Setup", icon="📦", url_path="repository")
        pages["generate"] = st.Page(page_generate, title="Generate Tasks", icon="⚡", url_path="generate")
    pages["tasks"] = st.Page(page_tasks, title="Saved Tasks", icon="🗂️", url_path="tasks")
    pages["results"] = st.Page(page_results, title="Results & Benchmark", icon="📊", url_path="results")
    st.session_state["_pages"] = pages

    nav = st.navigation(list(pages.values()), position="top")
    try:
        _render_sidebar(ctx)
        nav.run()
    finally:  # also runs on st.rerun / st.switch_page
        _save_prefs()


if __name__ == "__main__" or st.runtime.exists():
    render_app()
