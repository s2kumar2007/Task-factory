"""Streamlit web interface for coding-task-factory (single-page workflow backed by src/service.py)."""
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
from src.llm import DEFAULT_MODELS, LLMError, list_provider_models
from src.pipeline import FUNNEL_STAGES
from src.report import failure_analysis, funnel_counts, load_generation, load_repairs
from src.sandbox import Sandbox
from src.schemas import load_settings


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


def _render_sidebar(settings, env: Dict[str, Any], read_only: bool) -> None:
    st.sidebar.title("Provider & Environment")
    if not read_only:
        providers = ["mock", "gemini", "groq", "deepseek", "nvidia"]
        avail = [p for p, ok in env["provider_keys"].items() if ok]
        default_prov = avail[0] if (settings.llm.provider == "mock" and avail) else settings.llm.provider
        cur_prov = st.session_state.get("provider", default_prov)
        idx = providers.index(cur_prov) if cur_prov in providers else 0
        provider = st.sidebar.selectbox("LLM Provider", providers, index=idx)
        default_model = DEFAULT_MODELS.get(provider, "mock")
        if st.session_state.get("_last_provider") != provider:
            st.session_state["model"] = default_model if provider != settings.llm.provider else (settings.llm.model or default_model)
            st.session_state["_last_provider"] = provider
        model = st.sidebar.text_input("Model", value=st.session_state.get("model", default_model))
        st.session_state.update(provider=provider, model=model)

        if provider != "mock":
            has_key = env["provider_keys"].get(provider, False)
            if has_key and st.sidebar.button("Load Available Models", use_container_width=True):
                try:
                    st.session_state[f"models_{provider}"] = list_provider_models(provider)
                except LLMError as exc:
                    st.sidebar.error(str(exc))
            avail_models = st.session_state.get(f"models_{provider}")
            if avail_models:
                picked = st.sidebar.selectbox("Available models", avail_models, index=avail_models.index(model) if model in avail_models else 0)
                if picked != model:
                    st.session_state["model"] = picked
                    st.rerun()
            if has_key:
                st.sidebar.success(f"{provider.upper()}_API_KEY is saved and active")
            else:
                st.sidebar.warning(f"{provider.upper()}_API_KEY not set yet")
            new_key = st.sidebar.text_input(
                f"Enter {provider.upper()} API Key",
                type="password",
                placeholder="Paste key and click Save",
                key="sidebar_api_key_input",
            )
            c_save, c_clr = st.sidebar.columns(2)
            if c_save.button("Save Key", use_container_width=True) and new_key.strip():
                service.save_provider_key(provider, new_key.strip(), persist_env=True)
                st.session_state["api_key"] = new_key.strip()
                st.sidebar.success("Key saved (persists across reloads)!")
                st.rerun()
            if has_key and c_clr.button("Clear Key", use_container_width=True):
                service.save_provider_key(provider, "", persist_env=True)
                st.session_state["api_key"] = ""
                st.rerun()
        else:
            st.sidebar.warning("Mock mode active (offline canned tasks, labeled MOCK).")
        st.sidebar.divider()

    st.sidebar.caption(f"Python {env['python_version']} | Free disk: {env['disk_free_gb']} GB")
    if not read_only:
        sb_opts = ["local", "auto", "docker"] if env["docker_available"] else ["local", "auto"]
        cur_sb = st.session_state.get("sandbox_mode", "local")
        st.session_state["sandbox_mode"] = st.sidebar.selectbox(
            "Sandbox mode", sb_opts, index=sb_opts.index(cur_sb) if cur_sb in sb_opts else 0,
            help="local is ~10x faster on Windows; docker gives full --network none container isolation.",
        )
        val_speed = st.sidebar.selectbox(
            "Validation speed", ["Fast (2 flaky, 3 mutants)", "Standard (3 flaky, 10 mutants)"],
            index=0 if st.session_state.get("val_fast", True) else 1,
        )
        st.session_state["val_fast"] = val_speed.startswith("Fast")
    st.sidebar.write(f"Git: {'OK' if env['git_available'] else 'MISSING'}")
    if env["docker_available"]:
        st.sidebar.success(f"Sandbox: docker ({env['docker_image']})")
    else:
        st.sidebar.info("Sandbox: local fallback (start Docker Desktop for container isolation)")
    saved_keys = [k for k, v in env["provider_keys"].items() if v]
    st.sidebar.caption(f"Saved keys: {', '.join(saved_keys) if saved_keys else 'none'}")
    if read_only:
        st.sidebar.warning("READ-ONLY MODE (FACTORY_READ_ONLY=1)")


def _render_repo_and_setup(settings) -> None:
    st.header("1. Target Repository & Options")
    c1, c2, c3 = st.columns([4, 1.5, 1.5])
    repo_spec = c1.text_input(
        "GitHub URL or local repository path",
        value=st.session_state.get("repo_spec", settings.repo or "repos/sample-shop-api"),
        placeholder="https://github.com/owner/repo or repos/sample-shop-api",
    )
    if repo_spec != st.session_state.get("repo_spec"):
        st.session_state.pop("preflight", None)
    ref = c2.text_input("Git branch / tag / SHA (optional)", value=st.session_state.get("repo_ref", ""))
    st.session_state["repo_spec"] = repo_spec
    st.session_state["repo_ref"] = ref
    c3.write("")
    c3.write("")
    if c3.button("Check Repo (Preflight)", use_container_width=True):
        with st.spinner("Cloning / analyzing repository..."):
            st.session_state["preflight"] = service.run_preflight(repo_spec, ref=ref or None, settings=settings)

    pre = st.session_state.get("preflight")
    if pre is not None:
        cols = st.columns(len(pre.checks)) if len(pre.checks) <= 4 else st.columns(4)
        for idx, c in enumerate(pre.checks):
            box = cols[idx % len(cols)]
            (box.success if c.passed else box.error)(f"**{c.name}**: {c.detail}")

    g1, g2, g3, g4 = st.columns(4)
    st.session_state["n_per_track"] = g1.number_input(
        "Tasks per track (n)", min_value=1, max_value=50,
        value=int(st.session_state.get("n_per_track", settings.generation.n_per_track)),
    )
    st.session_state["track"] = g2.selectbox("Track", ["both", "A", "B"], index=0)
    st.session_state["track_b_mode"] = g3.selectbox("Track B mode", ["mixed", "ast", "llm"], index=0)
    st.session_state["seed"] = g4.number_input(
        "Seed", min_value=0, max_value=999999,
        value=int(st.session_state.get("seed", settings.seed)),
    )
    st.session_state["clean_bank"] = st.checkbox(
        "Clear previous tasks & results before generating (recommended when switching repos)",
        value=bool(st.session_state.get("clean_bank", True)),
    )


def _render_generate_section(settings, env: Dict[str, Any]) -> None:
    st.header("2. Generate & Validate Tasks")
    prov = st.session_state.get("provider", settings.llm.provider)
    model = st.session_state.get("model", settings.llm.model or DEFAULT_MODELS.get(prov, "mock"))
    has_key = prov == "mock" or bool(st.session_state.get("api_key") or env["provider_keys"].get(prov) or os.environ.get(f"{prov.upper()}_API_KEY"))

    if not has_key:
        avail = [k for k, v in env["provider_keys"].items() if v]
        hint = f" Or switch to **{', '.join(avail)}** in the left sidebar." if avail else ""
        st.warning(f"No API key saved for **{prov}**. Paste your `{prov.upper()}_API_KEY` in the left sidebar and click **Save Key**.{hint}")

    # Recover any active running job across browser reloads
    if "job_id" not in st.session_state:
        jobs = service.list_jobs()
        if jobs:
            st.session_state["job_id"] = jobs[-1]["job_id"]

    jid = st.session_state.get("job_id")
    active_job = None
    if jid:
        try:
            active_job = service.get_job(jid)
        except KeyError:
            st.session_state.pop("job_id", None)

    is_running = active_job is not None and active_job["status"] == "running"
    b1, b2, b3 = st.columns([1.5, 1, 3.5])
    if b1.button("Generate Tasks", type="primary", disabled=is_running or not has_key, use_container_width=True):
        try:
            val_fast = st.session_state.get("val_fast", True)
            new_jid = service.start_generation({
                "repo": st.session_state.get("repo_spec", settings.repo),
                "ref": st.session_state.get("repo_ref") or None,
                "provider": prov,
                "model": model or None,
                "api_key": st.session_state.get("api_key") or os.environ.get(f"{prov.upper()}_API_KEY") or None,
                "sandbox_mode": st.session_state.get("sandbox_mode", "local"),
                "flaky_runs": 2 if val_fast else settings.validation.flaky_runs,
                "mutation_count": 3 if val_fast else settings.validation.mutation_count,
                "n": st.session_state.get("n_per_track", settings.generation.n_per_track),
                "track": st.session_state.get("track", "both"),
                "track_b_mode": st.session_state.get("track_b_mode", settings.generation.track_b_mode),
                "seed": st.session_state.get("seed", settings.seed),
                "clean_bank": st.session_state.get("clean_bank", True),
            })
            st.session_state["job_id"] = new_jid
            st.rerun()
        except RuntimeError as exc:
            st.error(str(exc))

    if is_running and b2.button("Cancel", use_container_width=True):
        service.cancel_job(jid)
        st.rerun()

    b3.caption(f"Target: `{st.session_state.get('repo_spec', settings.repo)}` | Provider: `{prov}/{model}`")

    if active_job is not None:
        status = active_job["status"]
        elapsed = _fmt_duration(active_job.get("elapsed_sec"))
        eta = _fmt_duration(active_job.get("eta_sec")) if status == "running" else "0s"
        cur_t, tot_t = active_job.get("completed_tasks", 0), active_job.get("total_tasks", 0)
        detail = active_job.get("detail") or active_job["stage"]

        m1, m2, m3, m4 = st.columns(4)
        m1.metric("Status", status.upper())
        m2.metric("Tasks Progress", f"{cur_t} / {tot_t}" if tot_t else active_job["stage"])
        m3.metric("Elapsed Time", elapsed)
        m4.metric("Estimated Remaining", eta if status == "running" else "Done")

        st.progress(float(active_job["progress"]), text=detail)
        if status == "completed":
            saved_n = (active_job.get("result") or {}).get("funnel", {}).get("saved", 0)
            gen_n = (active_job.get("result") or {}).get("funnel", {}).get("generated", 0)
            st.success(f"Completed in {elapsed}! Saved **{saved_n} / {gen_n}** validated tasks below.")
        elif status == "failed":
            st.error(f"Job failed: {active_job.get('error')}")
        elif status == "cancelled":
            st.warning("Job was cancelled.")

        with st.expander("Live Execution Log", expanded=is_running or status == "failed"):
            st.code("\n".join(active_job["log_lines"][-40:]) or "Waiting for output...", language="text")

        if is_running:
            time.sleep(1.0)
            st.rerun()


def _render_results_and_benchmark(settings, env: Dict[str, Any], read_only: bool) -> None:
    st.header("3. Results, Funnel & Benchmark")
    r_dir = ROOT / settings.results_dir
    l_dir = ROOT / settings.logs_dir
    t_dir = ROOT / settings.tasks_dir

    records = load_generation(r_dir)
    tasks_rows = service.list_tasks(settings=settings)
    if records or tasks_rows:
        counts = funnel_counts(records) if records else {}
        c1, c2, c3, c4 = st.columns(4)
        c1.metric("Tasks Saved", f"{len(tasks_rows)}" + (f" / {counts.get('generated', len(tasks_rows))}" if counts else ""))
        scores = [r["mutation_score"] for r in tasks_rows if r["mutation_score"] is not None]
        c2.metric("Avg Mutation Score", f"{sum(scores)/len(scores):.2f}" if scores else "n/a")
        c3.metric("Flaky-Free", "Yes" if tasks_rows and all(r["flaky_identical"] for r in tasks_rows) else "n/a")
        c4.metric("Repaired Tasks", str(sum(1 for r in tasks_rows if r["repair_attempts"] > 0)))

        if counts:
            ch1, ch2 = st.columns(2)
            with ch1:
                st.write("**Validation Funnel**")
                st.table([{"stage": s, "candidates": counts.get(s, 0)} for s in FUNNEL_STAGES])
            with ch2:
                analysis = failure_analysis(records, load_repairs(l_dir))
                st.write("**Why Candidates Failed**")
                if analysis["by_gate"]:
                    st.dataframe([{"gate": g, **vals} for g, vals in analysis["by_gate"].items()], use_container_width=True)
                else:
                    st.info("No gate failures in the last run.")
    else:
        st.info("No generation results yet. Enter a repo above and click **Generate Tasks**.")

    st.subheader("Benchmark (Pass@1)")
    st.caption("Measures what % of your generated tasks an AI model solves on the first try (hidden tests + regression suite).")
    if not read_only:
        prov = st.session_state.get("provider", settings.llm.provider)
        mod = st.session_state.get("model", DEFAULT_MODELS.get(prov, "mock"))
        has_real_key = prov != "mock" and bool(st.session_state.get("api_key") or env["provider_keys"].get(prov) or os.environ.get(f"{prov.upper()}_API_KEY"))
        default_eval = f"{prov}:{mod}" if has_real_key else "mock-weak,mock-medium,mock-strong"
        b1, b2 = st.columns([3, 1])
        models_str = b1.text_input("Model specs to evaluate (comma-separated)", value=default_eval)
        b2.write("")
        b2.write("")
        if b2.button("Run Benchmark", use_container_width=True):
            specs = [m.strip() for m in models_str.split(",") if m.strip()]
            prov = st.session_state.get("provider", settings.llm.provider)
            key = st.session_state.get("api_key") or os.environ.get(f"{prov.upper()}_API_KEY") or ""
            api_keys = {prov: key} if key and prov != "mock" else None
            eval_cfg = settings.model_copy(deep=True)
            eval_cfg.sandbox.mode = st.session_state.get("sandbox_mode", "local")
            with st.spinner("Evaluating models on saved tasks..."):
                service.run_eval(specs, repo_spec=st.session_state.get("repo_spec", settings.repo), ref=st.session_state.get("repo_ref") or None, settings=eval_cfg, api_keys=api_keys)
            service.build_report(eval_cfg)
            st.rerun()

    eval_path = r_dir / "eval.json"
    if eval_path.exists():
        ev = json.loads(eval_path.read_text(encoding="utf-8"))
        mock_m = {k: v for k, v in ev.get("models", {}).items() if k.startswith("mock")}
        real_m = {k: v for k, v in ev.get("models", {}).items() if not k.startswith("mock")}
        ec1, ec2 = st.columns(2)
        with ec1:
            st.write("**Mock provider results (offline harness check)**")
            if mock_m:
                st.dataframe([{"model": k, "pass_at_1": v["pass_at_1"], "passed": f"{v['passed']}/{v['n']}"} for k, v in mock_m.items()], use_container_width=True)
            else:
                st.info("No mock evaluation recorded.")
        with ec2:
            st.write("**Real model results**")
            if real_m:
                st.dataframe([{"model": k, "pass_at_1": v["pass_at_1"], "passed": f"{v['passed']}/{v['n']}"} for k, v in real_m.items()], use_container_width=True)
            else:
                st.info("No real-model run yet.")

    report_path = r_dir / "report.html"
    d1, d2, d3, d4 = st.columns(4)
    if report_path.exists():
        d1.download_button("Download report.html", data=report_path.read_bytes(), file_name="report.html", mime="text/html", use_container_width=True)
    if t_dir.exists() and any(t_dir.iterdir()):
        d2.download_button("Download tasks.zip", data=_zip_tasks_bytes(t_dir), file_name="tasks.zip", mime="application/zip", use_container_width=True)
    if not read_only and d3.button("Export SWE-bench JSONL", use_container_width=True):
        repo = service.resolve_repo(st.session_state.get("repo_spec", settings.repo), workspace_dir=ROOT / "workspace", ref=st.session_state.get("repo_ref") or None, settings=settings.repo_source)
        out_j = export_tasks(t_dir, repo, Sandbox(mode=settings.sandbox.mode), ROOT / "exported", layout="swebench", package_layout=settings.package_layout)
        st.success(f"Exported to {out_j}")
    if not read_only and d4.button("Publish Static Report (docs/)", use_container_width=True):
        idx = service.publish_static_report(settings=settings)
        st.success(f"Published to {idx}")

    if report_path.exists():
        with st.expander("Full HTML Report Preview", expanded=False):
            components.html(report_path.read_text(encoding="utf-8"), height=700, scrolling=True)


def _render_tasks_and_proof(settings, read_only: bool) -> None:
    st.header("4. Generated Tasks & Validation Proof")
    rows = service.list_tasks(settings=settings)
    if not rows:
        st.info("No saved tasks yet.")
        return

    f1, f2 = st.columns(2)
    track_f = f1.multiselect("Filter by Track", sorted({r["track"] for r in rows}), default=sorted({r["track"] for r in rows}))
    diff_f = f2.multiselect("Filter by Difficulty", sorted({r["difficulty"] for r in rows}), default=sorted({r["difficulty"] for r in rows}))
    filtered = [r for r in rows if r["track"] in track_f and r["difficulty"] in diff_f]
    st.dataframe(filtered, use_container_width=True)

    if not filtered:
        return

    chosen = st.selectbox("Select a task to inspect or run validation proof", [r["task_id"] for r in filtered])
    det = service.load_task_details(chosen, settings=settings)

    if not read_only:
        if st.button("Run Validation Proof (Base -> Patch -> Regression -> Removed)", type="primary"):
            proof_cfg = settings.model_copy(deep=True)
            proof_cfg.sandbox.mode = st.session_state.get("sandbox_mode", "local")
            with st.spinner(f"Running 4-step sandbox proof on {chosen}..."):
                st.session_state["proof_result"] = service.run_demo(
                    task_id=chosen,
                    repo_spec=st.session_state.get("repo_spec", settings.repo),
                    ref=st.session_state.get("repo_ref") or None,
                    settings=proof_cfg,
                )
        proof = st.session_state.get("proof_result")
        if proof and proof.get("task_id") == chosen:
            pcols = st.columns(len(proof["steps"]))
            for col, step in zip(pcols, proof["steps"]):
                (col.success if step["passed"] else col.error)(f"**{step['name']}**\n\n{step['label']} ({step['detail']})")
            st.caption(f"Proof completed in {proof['duration_sec']}s")

    st.markdown(det["instruction"])
    t1, t2, t3 = st.tabs(["Solution Patch", "Hidden Tests (test_task.py)", "Metadata & Gates"])
    with t1:
        st.code(det["solution_patch"], language="diff")
    with t2:
        st.code(det["test_code"], language="python")
    with t3:
        st.json(det["metadata"])


def render_app() -> None:
    st.set_page_config(page_title="coding-task-factory", layout="wide")
    service.load_local_env()
    settings = load_settings()
    read_only = is_read_only()
    env = service.environment_check(settings)

    st.title("coding-task-factory")
    st.caption("Turn any Python repository into validated, benchmark-ready coding tasks.")
    _render_sidebar(settings, env, read_only)

    if not read_only:
        _render_repo_and_setup(settings)
        st.divider()
        _render_generate_section(settings, env)
        st.divider()
    _render_results_and_benchmark(settings, env, read_only)
    st.divider()
    _render_tasks_and_proof(settings, read_only)


if __name__ == "__main__" or st.runtime.exists():
    render_app()
