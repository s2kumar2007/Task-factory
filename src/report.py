"""Charts (PNG) and a static results/report.html: funnel, diversity table, Pass@1."""
from __future__ import annotations

import base64
import html
import json
from collections import defaultdict
from pathlib import Path
from statistics import mean
from typing import Dict, List, Optional

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

from src.bank import TaskBank  # noqa: E402
from src.pipeline import FUNNEL_STAGES  # noqa: E402

DIFFICULTIES = ["easy", "medium", "hard"]
COLORS = {"easy": "#4c9f70", "medium": "#e0a030", "hard": "#c8553d"}
STAGE_LABELS = ["Generated", "Gate 1\nbase fails", "Gate 2\npatch passes", "Gate 3\nregression ok", "Flaky / mutation\n/ interface", "Saved\n(diverse)"]


def load_generation(results_dir: Path) -> List[dict]:
    path = results_dir / "generation_log.json"
    data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    return [r for track in ("A", "B") for r in data.get(track, [])]


def funnel_counts(records: List[dict]) -> Dict[str, int]:
    return {name: sum(1 for r in records if r["final_stage"] >= i) for i, name in enumerate(FUNNEL_STAGES)}


def load_tasks(tasks_dir: Path) -> List[dict]:
    bank = TaskBank(tasks_dir)
    return [json.loads((d / "metadata.json").read_text(encoding="utf-8")) for d in bank.task_dirs()]


def load_repairs(logs_dir: Path) -> List[dict]:
    path = logs_dir / "repairs.jsonl"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def update_run_summary(
    results_dir: Path,
    timings: Optional[Dict[str, float]] = None,
    llm_stats: Optional[Dict[str, Dict[str, int]]] = None,
    price_table: Optional[Dict[str, Dict[str, float]]] = None,
) -> Dict[str, object]:
    """Merge stage timings and per-provider/model LLM call/token/cache stats into results/run_summary.json."""
    results_dir.mkdir(parents=True, exist_ok=True)
    path = results_dir / "run_summary.json"
    data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {"timings": {}, "llm": {}}
    if timings:
        for k, v in timings.items():
            data["timings"][k] = round(float(v), 2)
        stage_keys = ("analyze", "generate", "validate", "repair", "eval", "report")
        data["timings"]["total"] = round(sum(float(data["timings"].get(k, 0.0)) for k in stage_keys), 2)
    if llm_stats:
        for key, st in llm_stats.items():
            cur = data["llm"].setdefault(key, {"calls": 0, "cache_hits": 0, "cache_misses": 0, "prompt_tokens": 0, "completion_tokens": 0})
            for field in ("calls", "cache_hits", "cache_misses", "prompt_tokens", "completion_tokens"):
                cur[field] = cur.get(field, 0) + int(st.get(field, 0))
            if price_table and key in price_table:
                prices = price_table[key]
                cost = (cur["prompt_tokens"] * prices.get("prompt", 0.0) + cur["completion_tokens"] * prices.get("completion", 0.0)) / 1_000_000
                cur["estimated_cost_usd"] = round(cost, 6)
    path.write_text(json.dumps(data, indent=2, sort_keys=True), encoding="utf-8", newline="\n")
    return data


def classify_failure_reason(error: str, gate: str = "") -> str:
    low = (error or "").lower()
    if "git apply failed" in low or "patch failed" in low or "does not apply" in low or "patch_apply_error" in low:
        return "patch did not apply"
    if "collection/import error" in low or "importerror" in low or "modulenotfounderror" in low:
        return "import error"
    if "passes on the base" in low:
        return "test passes on base"
    if "non-assertion error" in low:
        return "non-assertion failure"
    if "timed out" in low:
        return "timeout"
    if gate == "interface" or "not mentioned in prompt" in low:
        return "interface mismatch"
    if gate == "mutation" or "survived" in low:
        return "low mutation score"
    if gate == "flaky":
        return "flaky test"
    if gate == "gate3" or "existing tests fail" in low:
        return "regression failure"
    if gate == "gate2" or "fails after applying" in low:
        return "hidden test failure"
    if gate == "generation":
        return "generation / schema error"
    if gate == "diversity":
        return "near-duplicate filtered"
    return "other"


def failure_analysis(records: List[dict], repairs: List[dict]) -> Dict[str, object]:
    """Summarize failures per gate, failure reasons, and repair success rates."""
    gates_order = ["generation", "gate1", "gate2", "gate3", "flaky", "mutation", "interface", "diversity"]
    gate_stats: Dict[str, Dict[str, object]] = {}
    reasons: Dict[str, int] = defaultdict(int)

    for r in repairs:
        reasons[classify_failure_reason(r.get("error", ""), r.get("gate", ""))] += 1
    for r in records:
        if r.get("status") != "saved" and not r.get("repair_attempts_used"):
            reasons[classify_failure_reason(r.get("note", ""), r.get("failed_check") or "")] += 1

    for g in gates_order:
        final_fail = sum(1 for r in records if r.get("status") != "saved" and r.get("failed_check") == g)
        attempts = [r for r in repairs if r.get("gate") == g]
        fixed = sum(1 for r in attempts if r.get("outcome") == "fixed")
        if final_fail or attempts:
            rate = f"{100 * fixed / len(attempts):.0f}%" if attempts else "n/a"
            gate_stats[g] = {
                "final_failures": final_fail,
                "repair_attempts": len(attempts),
                "repaired": fixed,
                "repair_rate": rate,
            }
    return {"by_gate": gate_stats, "by_reason": dict(sorted(reasons.items(), key=lambda kv: (-kv[1], kv[0])))}


def diversity(tasks: List[dict]) -> Dict[str, Dict[str, List[dict]]]:
    table: Dict[str, Dict[str, List[dict]]] = defaultdict(lambda: defaultdict(list))
    for t in tasks:
        table[t["category"]][t["difficulty"]].append(t)
    return table


# ----------------------------------------------------------------------------- charts
def chart_funnel(counts: Dict[str, int], out: Path) -> None:
    values = [counts[name] for name in FUNNEL_STAGES]
    fig, ax = plt.subplots(figsize=(8, 4))
    bars = ax.barh(STAGE_LABELS[::-1], values[::-1], color="#3d6fb6")
    for bar, value in zip(bars, values[::-1]):
        ax.text(bar.get_width() + 0.2, bar.get_y() + bar.get_height() / 2, str(value), va="center")
    ax.set_xlabel("candidate tasks")
    ax.set_title("Validation funnel")
    ax.set_xlim(0, max(values + [1]) * 1.12)
    fig.tight_layout()
    fig.savefig(out, dpi=130)
    plt.close(fig)


def chart_pass_at_1(models: Dict[str, dict], out: Path) -> None:
    names = list(models)
    fig, ax = plt.subplots(figsize=(8, 4))
    groups = ["overall"] + DIFFICULTIES
    width = 0.8 / max(len(names), 1)
    for i, name in enumerate(names):
        stats = models[name]
        values = [stats["pass_at_1"]] + [(stats["by_difficulty"].get(d) or {}).get("pass_at_1") or 0 for d in DIFFICULTIES]
        xs = [j + i * width for j in range(len(groups))]
        bars = ax.bar(xs, values, width, label=name)
        for bar, value in zip(bars, values):
            ax.text(bar.get_x() + bar.get_width() / 2, value + 0.01, f"{value:.2f}", ha="center", fontsize=8)
    ax.set_xticks([j + width * (len(names) - 1) / 2 for j in range(len(groups))], groups)
    ax.set_ylim(0, 1.3)
    ax.set_ylabel("Pass@1")
    ax.set_title("Pass@1 by model and difficulty")
    ax.legend(ncol=3, loc="upper center")
    fig.tight_layout()
    fig.savefig(out, dpi=130)
    plt.close(fig)


def chart_diversity(tasks: List[dict], out: Path) -> None:
    table = diversity(tasks)
    cats = sorted(table)
    fig, ax = plt.subplots(figsize=(8, max(3, 0.35 * len(cats) + 1)))
    left = [0] * len(cats)
    for d in DIFFICULTIES:
        counts = [len(table[c][d]) for c in cats]
        ax.barh(cats, counts, left=left, color=COLORS[d], label=d)
        left = [a + b for a, b in zip(left, counts)]
    ax.set_xlabel("saved tasks")
    ax.set_title("Task diversity: type x difficulty")
    ax.legend()
    fig.tight_layout()
    fig.savefig(out, dpi=130)
    plt.close(fig)


# ----------------------------------------------------------------------------- html
def _img(path: Path, alt: str) -> str:
    return f'<img alt="{html.escape(alt)}" src="data:image/png;base64,{base64.b64encode(path.read_bytes()).decode()}">'


def _table(headers: List[str], rows: List[List[str]]) -> str:
    head = "".join(f"<th>{html.escape(h)}</th>" for h in headers)
    body = "".join("<tr>" + "".join(f"<td>{c}</td>" for c in row) + "</tr>" for row in rows)
    return f"<table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>"


def _stats(tasks: List[dict]) -> Dict[str, object]:
    scores = [t["validation"]["mutation_score"] for t in tasks if t["validation"]["mutation_score"] is not None]
    return {
        "saved": len(tasks), "mutation_avg": round(mean(scores), 3) if scores else None, "mutation_scored": len(scores),
        "repaired": sum(1 for t in tasks if t["validation"]["repair_attempts_used"] > 0),
        "flaky_all_identical": all(t["validation"]["flaky_runs_identical"] for t in tasks) if tasks else False,
        "difficulties": sorted({t["difficulty"] for t in tasks}),
    }


def _provenance_banner(tasks: List[dict]) -> str:
    pairs = sorted({(t.get("provider", "unknown"), t.get("model", "unknown")) for t in tasks})
    if not pairs:
        return "<p><strong>Generated by:</strong> unknown</p>"
    labels = ", ".join(f"<code>{html.escape(p)}/{html.escape(m)}</code>" for p, m in pairs)
    is_mock = any(p.startswith("mock") for p, _ in pairs)
    badge = (
        ' <span style="background:#ffe8cc;color:#8a4500;padding:.15rem .45rem;border-radius:4px;font-weight:700">MOCK</span>'
        " (offline mock provider — not a real LLM)"
        if is_mock
        else ""
    )
    return f"<p><strong>Generated by:</strong> {labels}{badge}</p>"


def build_report(results_dir: Path, tasks_dir: Path, logs_dir: Optional[Path] = None) -> Path:
    results_dir.mkdir(parents=True, exist_ok=True)
    logs_dir = logs_dir or (results_dir.parent / "logs")
    records, tasks, repairs = load_generation(results_dir), load_tasks(tasks_dir), load_repairs(logs_dir)
    counts = funnel_counts(records)
    analysis = failure_analysis(records, repairs)
    eval_path = results_dir / "eval.json"
    evaluation: Optional[dict] = json.loads(eval_path.read_text(encoding="utf-8")) if eval_path.exists() else None
    chart_funnel(counts, results_dir / "funnel.png")
    chart_diversity(tasks, results_dir / "diversity.png")
    if evaluation:
        chart_pass_at_1(evaluation["models"], results_dir / "pass_at_1.png")
    stats = _stats(tasks)

    parts = ["<!doctype html><html><head><meta charset='utf-8'><title>coding-task-factory report</title><style>"
             "body{font-family:system-ui,sans-serif;max-width:1000px;margin:2rem auto;padding:0 1rem;color:#1d2330}"
             "table{border-collapse:collapse;width:100%;margin:1rem 0;font-size:.9rem}th,td{border:1px solid #d5d9e2;padding:.35rem .5rem;text-align:left;vertical-align:top}"
             "th{background:#f0f3f9}img{max-width:100%}.cards{display:flex;gap:1rem;flex-wrap:wrap}.card{border:1px solid #d5d9e2;border-radius:8px;padding:.6rem 1rem}"
             ".card b{display:block;font-size:1.5rem}code{background:#f0f3f9;padding:0 .25rem}</style></head><body>",
             "<h1>coding-task-factory: results</h1>",
             _provenance_banner(tasks)]
    parts.append("<div class='cards'>" + "".join(
        f"<div class='card'><b>{value}</b>{label}</div>" for value, label in [
            (f"{counts['saved']} / {counts['generated']}", "tasks saved / generated"),
            (stats["mutation_avg"] if stats["mutation_avg"] is not None else "n/a", f"average mutation score ({stats['mutation_scored']} scored tasks)"),
            ("yes" if stats["flaky_all_identical"] else "no", "all saved tasks give identical results over repeated runs"),
            (stats["repaired"], "saved tasks that needed the repair loop"),
            (", ".join(stats["difficulties"]) or "none", "difficulty levels")]) + "</div>")

    parts.append("<h2>1. Validation funnel</h2>")
    parts.append(_img(results_dir / "funnel.png", "validation funnel"))
    parts.append(_table(["Stage", "Candidates"], [[html.escape(n.replace("_", " / ")), str(counts[n])] for n in FUNNEL_STAGES]))
    lost = [r for r in records if r["status"] != "saved"]
    if lost:
        parts.append("<p>Candidates that were not saved:</p>" + _table(
            ["Task", "Outcome", "Stopped at", "Repair attempts", "Detail"],
            [[html.escape(r["task_id"]), r["status"], html.escape(str(r["failed_check"])), str(r["repair_attempts_used"]), html.escape(r["note"])] for r in lost]))

    parts.append("<h2>2. Diversity: type x difficulty x files</h2>")
    parts.append(_img(results_dir / "diversity.png", "diversity"))
    table = diversity(tasks)
    rows = []
    for category in sorted(table):
        cells = []
        for d in DIFFICULTIES:
            items = table[category][d]
            files = sorted({Path(f).name for t in items for f in t["target_files"]})
            cells.append(f"{len(items)}<br><small>{html.escape(', '.join(files))}</small>" if items else "-")
        rows.append([f"<code>{html.escape(category)}</code>", *cells, str(sum(len(table[category][d]) for d in DIFFICULTIES))])
    parts.append(_table(["Task type", *DIFFICULTIES, "total"], rows))
    for track, label in (("A", "Track A (feature / edge case)"), ("B", "Track B (bug injection)")):
        sub = [t for t in tasks if t["track"] == track]
        extra = ""
        if track == "B" and sub:
            origins = defaultdict(int)
            for t in sub:
                origins[t.get("bug_origin") or "ast"] += 1
            extra = " (bug origins: " + ", ".join(f"{k}={v}" for k, v in sorted(origins.items())) + ")"
        parts.append(f"<p>{label}: {len(sub)} tasks over {len({f for t in sub for f in t['target_files']})} distinct target files and {len({t['category'] for t in sub})} task types.{html.escape(extra)}</p>")

    def _eval_table(subset: Dict[str, dict]) -> str:
        return _table(
            ["Model", "Pass@1", *DIFFICULTIES, "Track A", "Track B", "Failure types"],
            [[html.escape(name), f"{s['pass_at_1']:.2f} ({s['passed']}/{s['n']})",
              *[f"{s['by_difficulty'][d]['pass_at_1']:.2f} ({s['by_difficulty'][d]['passed']}/{s['by_difficulty'][d]['n']})" if d in s["by_difficulty"] else "-" for d in DIFFICULTIES],
              *[f"{s['by_track'][t]['pass_at_1']:.2f}" if t in s["by_track"] else "-" for t in ("A", "B")],
              html.escape(", ".join(f"{k}: {v}" for k, v in s["failure_types"].items()) or "none")] for name, s in subset.items()],
        )

    measured = evaluation.get("measured_difficulty", {}) if evaluation else {}
    mock_models = {k: v for k, v in evaluation["models"].items() if k.startswith("mock")} if evaluation else {}
    real_models = {k: v for k, v in evaluation["models"].items() if not k.startswith("mock")} if evaluation else {}

    parts.append("<h2>3a. Mock provider results (offline harness check, not real model quality)</h2>")
    if mock_models:
        parts.append(f"<p><small>Chart &amp; table produced by simulated models: {html.escape(', '.join(sorted(mock_models)))}.</small></p>")
        parts.append(_img(results_dir / "pass_at_1.png", "Pass@1 (mock)"))
        parts.append(_eval_table(mock_models))
    else:
        parts.append("<p>No mock-model evaluation recorded.</p>")

    parts.append("<h2>3b. Real model results</h2>")
    if real_models:
        parts.append(f"<p><small>Evaluated real models: {html.escape(', '.join(sorted(real_models)))}.</small></p>")
        parts.append(_eval_table(real_models))
        if measured and tasks:
            agree = sum(1 for t in tasks if measured.get(t["task_id"]) == t["difficulty"])
            total_m = sum(1 for t in tasks if t["task_id"] in measured)
            pct = f"{100 * agree / total_m:.0f}%" if total_m else "n/a"
            parts.append(f"<p>Heuristic vs measured difficulty agreement: {agree}/{total_m} ({pct})</p>")
            agree_rows = []
            for h in DIFFICULTIES:
                row_counts = [str(sum(1 for t in tasks if t["difficulty"] == h and measured.get(t["task_id"]) == m)) for m in DIFFICULTIES]
                agree_rows.append([f"heuristic: {h}", *row_counts])
            parts.append(_table(["Heuristic \\ Measured", *DIFFICULTIES], agree_rows))
    else:
        parts.append("<p>No real-model run yet. Run <code>python main.py eval --models groq:&lt;model&gt;,nvidia:&lt;model&gt;</code> with API keys.</p>")

    parts.append("<h2>4. Why candidates failed</h2>")
    if analysis["by_gate"]:
        parts.append(_table(
            ["Gate / Stage", "Final failures", "Repair attempts", "Repaired", "Repair success rate"],
            [[html.escape(g), str(d["final_failures"]), str(d["repair_attempts"]), str(d["repaired"]), html.escape(str(d["repair_rate"]))]
             for g, d in analysis["by_gate"].items()],
        ))
    else:
        parts.append("<p>No gate failures recorded.</p>")
    if analysis["by_reason"]:
        parts.append(_table(
            ["Failure reason", "Count"],
            [[html.escape(reason), str(count)] for reason, count in analysis["by_reason"].items()],
        ))

    parts.append("<h2>5. Saved tasks</h2>")
    parts.append(_table(
        ["Task", "Track", "Heuristic", "Measured", "Type", "Files", "Mutation score", "Repairs", "Time (s)"],
        [[html.escape(t["task_id"]), t["track"], t["difficulty"], html.escape(measured.get(t["task_id"], "n/a")),
          html.escape(t["category"]), html.escape(", ".join(t["target_files"])),
          "n/a" if t["validation"]["mutation_score"] is None else f"{t['validation']['mutation_score']:.2f}",
          str(t["validation"]["repair_attempts_used"]), f"{t['validation']['execution_time_sec']:.1f}"] for t in tasks]))
    parts.append("<h2>6. Run summary (calls, tokens, cache &amp; timing)</h2>")
    summary_path = results_dir / "run_summary.json"
    if summary_path.exists():
        run_sum = json.loads(summary_path.read_text(encoding="utf-8"))
        llm_rows = [
            [html.escape(k), str(v.get("calls", 0)), str(v.get("cache_hits", 0)), str(v.get("cache_misses", 0)),
             str(v.get("prompt_tokens", 0)), str(v.get("completion_tokens", 0)),
             f"${v['estimated_cost_usd']:.6f}" if "estimated_cost_usd" in v else "n/a"]
            for k, v in sorted(run_sum.get("llm", {}).items())
        ]
        if llm_rows:
            parts.append(_table(["Provider / Model", "Calls", "Cache hits", "Cache misses", "Prompt tokens", "Completion tokens", "Est. cost"], llm_rows))
        timings = run_sum.get("timings", {})
        if timings:
            t_rows = [[html.escape(k), f"{float(v):.2f}s"] for k, v in timings.items()]
            parts.append(_table(["Stage", "Wall-clock time"], t_rows))
    else:
        parts.append("<p>No run summary recorded yet.</p>")
    parts.append("</body></html>")
    out = results_dir / "report.html"
    out.write_text("\n".join(parts), encoding="utf-8")
    return out


def final_summary(results_dir: Path, tasks_dir: Path) -> str:
    records, tasks = load_generation(results_dir), load_tasks(tasks_dir)
    counts, stats = funnel_counts(records), _stats(tasks)
    eval_path = results_dir / "eval.json"
    models = json.loads(eval_path.read_text(encoding="utf-8"))["models"] if eval_path.exists() else {}
    by_track = {t: sum(1 for x in tasks if x["track"] == t) for t in ("A", "B")}
    lines = [
        "=" * 64, "FINAL SUMMARY",
        f"tasks generated: {counts['generated']}   saved: {counts['saved']}  (Track A {by_track['A']}, Track B {by_track['B']})",
        "funnel: " + " -> ".join(f"{n} {counts[n]}" for n in FUNNEL_STAGES),
        f"difficulty levels among saved tasks: {', '.join(stats['difficulties'])}",
        f"average mutation score: {stats['mutation_avg']} over {stats['mutation_scored']} scored tasks   repaired tasks: {stats['repaired']}   flaky-free: {stats['flaky_all_identical']}",
    ]
    lines += [f"Pass@1 {name}: {s['pass_at_1']:.2f} ({s['passed']}/{s['n']})" for name, s in models.items()]
    return "\n".join(lines)
