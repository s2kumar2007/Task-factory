"""Streamlit web interface for coding-task-factory (calls src/service.py directly)."""
from __future__ import annotations

import io
import json
import os
import sys
import time
import zipfile
from pathlib import Path
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import streamlit as st
import streamlit.components.v1 as components

from src import service
from src.bank import export_tasks
from src.llm import DEFAULT_MODELS
from src.report import failure_analysis, funnel_counts, load_generation, load_repairs
from src.sandbox import Sandbox
from src.schemas import load_settings


def is_read_only() -> bool:
    return os.environ.get("FACTORY_READ_ONLY", "").strip().lower() in ("1", "true", "yes")


def visible_tabs(read_only: bool) -> List[str]:
    if read_only:
        return ["Task Browser", "Report & Publish"]
    return ["Setup & Repo", "Provider & API Key", "Generate", "Task Browser", "Validation Proof", "Benchmark", "Report & Publish"]


def _zip_tasks_bytes(tasks_dir: Path) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for p in sorted(tasks_dir.rglob("*")):
            if p.is_file():
                zf.write(p, p.relative_to(tasks_dir.parent))
    return buf.getvalue()


def _render_sidebar(env: Dict[str, Any], read_only: bool) -> None:
    st.sidebar.title("Environment")
    st.sidebar.caption(f"Python {env['python_version']} | Disk free: {env['disk_free_gb']} GB")
    st.sidebar.write(f"Git: {'OK' if env['git_available'] else 'MISSING (install git)'}")
    if env["docker_available"]:
        st.sidebar.success(f"Sandbox: docker ({env['docker_image']})")
    else:
        st.sidebar.info("Sandbox: local fallback (Docker not running — start Docker Desktop for container isolation)")
    keys = [k for k, v in env["provider_keys"].items() if v]
    if keys:
        st.sidebar.success(f"Env API keys: {', '.join(keys)}")
    else:
        st.sidebar.warning("No env API keys set: using mock provider unless a session key is entered (mock results are labeled MOCK)")
    if read_only:
        st.sidebar.warning("READ-ONLY MODE (FACTORY_READ_ONLY=1): run controls hidden")


def _render_setup_tab(settings, env) -> None:
    st.subheader("1. Repository & Generation Setup")
    col1, col2 = st.columns([3, 1])
    repo_spec = col1.text_input("GitHub URL or local repository path", value=st.session_state.get("repo_spec", settings.repo or "repos/sample-shop-api"))
    ref = col2.text_input("Git ref (optional)", value=st.session_state.get("repo_ref", ""))
    st.session_state["repo_spec"] = repo_spec
    st.session_state["repo_ref"] = ref

    if st.button("Check repo (Preflight)"):
        with st.spinner("Running preflight checks..."):
            pre = service.run_preflight(repo_spec, ref=ref or None, settings=settings)
        st.session_state["preflight"] = pre

    pre = st.session_state.get("preflight")
    if pre is not None:
        for c in pre.checks:
            (st.success if c.passed else st.error)(f"{'PASS' if c.passed else 'FAIL'} — {c.name}: {c.detail}")

    st.divider()
    g1, g2, g3, g4 = st.columns(4)
    st.session_state["n_per_track"] = g1.number_input("Tasks per track", min_value=1, max_value=50, value=int(st.session_state.get("n_per_track", settings.generation.n_per_track)))
    st.session_state["track"] = g2.selectbox("Track", ["both", "A", "B"], index=0)
    st.session_state["track_b_mode"] = g3.selectbox("Track B mode", ["mixed", "ast", "llm"], index=0)
    st.session_state["seed"] = g4.number_input("Seed", min_value=0, max_value=999999, value=int(st.session_state.get("seed", settings.seed)))


def _render_provider_tab(settings, env) -> None:
    st.subheader("2. LLM Provider & API Key")
    st.caption("Keys entered here stay ONLY in memory (`st.session_state`) for this session and are never saved to disk or logs.")
    providers = ["mock", "gemini", "groq", "deepseek", "nvidia"]
    current_prov = st.session_state.get("provider", settings.llm.provider)
    idx = providers.index(current_prov) if current_prov in providers else 0
    provider = st.selectbox("Provider", providers, index=idx, key="provider_select")
    default_model = DEFAULT_MODELS.get(provider, "mock")
    if st.session_state.get("_last_provider") != provider:
        st.session_state["model"] = default_model if provider != settings.llm.provider else (settings.llm.model or default_model)
        st.session_state["_last_provider"] = provider

    model = st.text_input("Model name", value=st.session_state.get("model", default_model))
    api_key = ""
    if provider != "mock":
        env_set = env["provider_keys"].get(provider, False)
        if env_set:
            st.success(f"`{provider.upper()}_API_KEY` is already set in the environment (entering a key below overrides it for this session).")
        api_key = st.text_input(f"{provider.upper()} API key (session-only)", type="password", value=st.session_state.get("api_key", ""))
    else:
        st.warning("Mock provider selected: generates offline canned tasks for testing. Results are labeled MOCK.")
    st.session_state.update(provider=provider, model=model, api_key=api_key)


def _render_generate_tab(settings, env) -> None:
    st.subheader("2. Generate & Validate Tasks")
    prov = st.session_state.get("provider", settings.llm.provider)
    has_key = prov == "mock" or bool(st.session_state.get("api_key") or env["provider_keys"].get(prov))
    if not has_key:
        avail = [k for k, v in env["provider_keys"].items() if v]
        hint = f" (or switch to {', '.join(avail)} which already has an env key)" if avail else ""
        st.warning(f"No API key set for `{prov}`. Enter your `{prov.upper()}_API_KEY` in the **Provider & API Key** tab{hint}.")
    c1, c2 = st.columns([1, 1])
    if c1.button("Generate tasks", type="primary"):
        try:
            jid = service.start_generation({
                "repo": st.session_state.get("repo_spec", settings.repo),
                "ref": st.session_state.get("repo_ref") or None,
                "provider": st.session_state.get("provider", settings.llm.provider),
                "model": st.session_state.get("model") or None,
                "api_key": st.session_state.get("api_key") or None,
                "n": st.session_state.get("n_per_track", settings.generation.n_per_track),
                "track": st.session_state.get("track", "both"),
                "track_b_mode": st.session_state.get("track_b_mode", settings.generation.track_b_mode),
                "seed": st.session_state.get("seed", settings.seed),
            })
            st.session_state["job_id"] = jid
        except RuntimeError as exc:
            st.error(str(exc))

    jid = st.session_state.get("job_id")
    if jid:
        job = service.get_job(jid)
        if job["status"] == "running" and c2.button("Cancel job"):
            service.cancel_job(jid)
            job = service.get_job(jid)
        st.progress(float(job["progress"]), text=f"Status: {job['status']} | Stage: {job['stage']}")
        if job["error"]:
            st.error(job["error"])
        st.text_area("Live log", value="\n".join(job["log_lines"][-40:]), height=220)
        if job["status"] == "running":
            time.sleep(0.5)
            st.rerun()

    r_dir = ROOT / settings.results_dir
    l_dir = ROOT / settings.logs_dir
    records = load_generation(r_dir)
    if records:
        st.write("**Funnel**")
        counts = funnel_counts(records)
        st.bar_chart(counts)
        analysis = failure_analysis(records, load_repairs(l_dir))
        if analysis["by_gate"]:
            st.write("**Failure analysis**")
            st.table([{"gate": g, **vals} for g, vals in analysis["by_gate"].items()])


def _render_browser_tab(settings) -> None:
    st.subheader("3. Task Browser")
    rows = service.list_tasks(settings=settings)
    if not rows:
        st.info("No saved tasks yet. Run Generate or `python main.py run-all --seed 42`.")
        return
    c1, c2 = st.columns(2)
    track_f = c1.multiselect("Track", sorted({r["track"] for r in rows}), default=sorted({r["track"] for r in rows}))
    diff_f = c2.multiselect("Difficulty", sorted({r["difficulty"] for r in rows}), default=sorted({r["difficulty"] for r in rows}))
    filtered = [r for r in rows if r["track"] in track_f and r["difficulty"] in diff_f]
    st.dataframe(filtered, use_container_width=True)

    if filtered:
        chosen = st.selectbox("Inspect task", [r["task_id"] for r in filtered])
        det = service.load_task_details(chosen, settings=settings)
        st.markdown(det["instruction"])
        t1, t2, t3 = st.tabs(["Solution Patch", "Tests", "Metadata & Gates"])
        with t1:
            st.code(det["solution_patch"], language="diff")
        with t2:
            st.code(det["test_code"], language="python")
        with t3:
            st.json(det["metadata"])


def _render_proof_tab(settings) -> None:
    st.subheader("4. Validation Proof (Base -> Patch -> Regression -> Removed)")
    rows = service.list_tasks(settings=settings)
    if not rows:
        st.info("No saved tasks found.")
        return
    chosen = st.selectbox("Select task for validation proof", [r["task_id"] for r in rows], key="proof_task")
    if st.button("Run proof", type="primary"):
        with st.spinner("Running 4-step sandbox proof..."):
            res = service.run_demo(task_id=chosen, repo_spec=st.session_state.get("repo_spec", settings.repo), ref=st.session_state.get("repo_ref") or None, settings=settings)
        st.session_state["proof_result"] = res
    res = st.session_state.get("proof_result")
    if res:
        for step in res["steps"]:
            (st.success if step["passed"] else st.error)(f"{step['name']}: {step['label']} ({step['detail']})")
        st.caption(f"Completed in {res['duration_sec']}s")


def _render_benchmark_tab(settings) -> None:
    st.subheader("5. Model Benchmark (Pass@1)")
    models_str = st.text_input("Model specs (comma-separated)", value="mock-weak,mock-medium,mock-strong")
    if st.button("Run eval", type="primary"):
        specs = [m.strip() for m in models_str.split(",") if m.strip()]
        prov = st.session_state.get("provider", settings.llm.provider)
        key = st.session_state.get("api_key") or ""
        api_keys = {prov: key} if key and prov != "mock" else None
        with st.spinner("Evaluating models..."):
            service.run_eval(specs, repo_spec=st.session_state.get("repo_spec", settings.repo), ref=st.session_state.get("repo_ref") or None, settings=settings, api_keys=api_keys)
        service.build_report(settings)

    eval_path = ROOT / settings.results_dir / "eval.json"
    if eval_path.exists():
        ev = json.loads(eval_path.read_text(encoding="utf-8"))
        mock_m = {k: v for k, v in ev.get("models", {}).items() if k.startswith("mock")}
        real_m = {k: v for k, v in ev.get("models", {}).items() if not k.startswith("mock")}
        st.write("**Mock provider results (offline harness check, not real model quality)**")
        if mock_m:
            st.table([{"model": k, "pass_at_1": v["pass_at_1"], "passed": f"{v['passed']}/{v['n']}"} for k, v in mock_m.items()])
        else:
            st.info("No mock evaluation recorded.")
        st.write("**Real model results**")
        if real_m:
            st.table([{"model": k, "pass_at_1": v["pass_at_1"], "passed": f"{v['passed']}/{v['n']}"} for k, v in real_m.items()])
        else:
            st.info("No real-model run yet.")


def _render_report_tab(settings, read_only: bool) -> None:
    st.subheader("6. Report & Publish")
    r_dir = ROOT / settings.results_dir
    t_dir = ROOT / settings.tasks_dir
    report_path = r_dir / "report.html"
    if not read_only and st.button("Rebuild report"):
        report_path = service.build_report(settings)

    c1, c2, c3, c4 = st.columns(4)
    if report_path.exists():
        html_bytes = report_path.read_bytes()
        c1.download_button("Download report.html", data=html_bytes, file_name="report.html", mime="text/html")
    if t_dir.exists() and any(t_dir.iterdir()):
        c2.download_button("Download tasks.zip", data=_zip_tasks_bytes(t_dir), file_name="tasks.zip", mime="application/zip")
    if not read_only and c3.button("Export SWE-bench JSONL"):
        repo = service.resolve_repo(st.session_state.get("repo_spec", settings.repo), workspace_dir=ROOT / "workspace", ref=st.session_state.get("repo_ref") or None, settings=settings.repo_source)
        out_j = export_tasks(t_dir, repo, Sandbox(mode=settings.sandbox.mode), ROOT / "exported", layout="swebench", package_layout=settings.package_layout)
        st.success(f"Exported to {out_j}")
    if not read_only and c4.button("Publish static report (docs/)"):
        idx = service.publish_static_report(settings=settings)
        st.success(f"Published static site to {idx}")

    if report_path.exists():
        components.html(report_path.read_text(encoding="utf-8"), height=750, scrolling=True)
    else:
        st.info("No report generated yet.")


def render_app() -> None:
    st.set_page_config(page_title="coding-task-factory", layout="wide")
    st.title("coding-task-factory")
    settings = load_settings()
    read_only = is_read_only()
    env = service.environment_check(settings)
    _render_sidebar(env, read_only)

    tab_names = visible_tabs(read_only)
    tabs = st.tabs(tab_names)
    mapping = dict(zip(tab_names, tabs))
    if "Setup & Repo" in mapping:
        with mapping["Setup & Repo"]:
            _render_setup_tab(settings, env)
    if "Provider & API Key" in mapping:
        with mapping["Provider & API Key"]:
            _render_provider_tab(settings, env)
    if "Generate" in mapping:
        with mapping["Generate"]:
            _render_generate_tab(settings, env)
    if "Task Browser" in mapping:
        with mapping["Task Browser"]:
            _render_browser_tab(settings)
    if "Validation Proof" in mapping:
        with mapping["Validation Proof"]:
            _render_proof_tab(settings)
    if "Benchmark" in mapping:
        with mapping["Benchmark"]:
            _render_benchmark_tab(settings)
    if "Report & Publish" in mapping:
        with mapping["Report & Publish"]:
            _render_report_tab(settings, read_only)


if __name__ == "__main__" or st.runtime.exists():
    render_app()
