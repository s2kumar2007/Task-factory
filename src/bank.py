"""Task bank: tasks/<task_id>/{prompt.md, instruction.md, solution.patch, test_task.py, metadata.json, task.toml[, bug.patch]}."""
from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Dict, List, Optional, Tuple


from src.generator import Candidate
from src.schemas import PackageLayoutSettings, TaskMetadata


class TaskBank:
    def __init__(
        self, tasks_dir: Path, similarity_threshold: float = 0.8, layout: Optional[PackageLayoutSettings] = None,
    ) -> None:
        self.dir = Path(tasks_dir)
        self.threshold = similarity_threshold
        self.layout = layout or PackageLayoutSettings()

    def task_dirs(self) -> List[Path]:
        return sorted(
            p for p in self.dir.glob("*")
            if (p / self.layout.metadata_json_file).exists() or (p / "metadata.json").exists()
        )

    def load_metadata(self, task_dir: Path) -> TaskMetadata:
        meta_path = task_dir / self.layout.metadata_json_file
        if not meta_path.exists():
            meta_path = task_dir / "metadata.json"
        return TaskMetadata.model_validate_json(meta_path.read_text(encoding="utf-8"))

    def _existing(self, exclude_id: str) -> List[Tuple[TaskMetadata, str]]:
        rows: List[Tuple[TaskMetadata, str]] = []
        for d in self.task_dirs():
            if d.name == exclude_id:
                continue
            p_path = d / self.layout.instruction_file
            if not p_path.exists():
                p_path = d / "prompt.md" if (d / "prompt.md").exists() else d / "instruction.md"
            rows.append((self.load_metadata(d), p_path.read_text(encoding="utf-8")))
        return rows

    def check_duplicate(self, cand: Candidate) -> Optional[str]:
        """Reason string if `cand` is a near-duplicate of a saved task, else None.
        Duplicate = same target files + same category, or TF-IDF cosine similarity of the prompts above the threshold."""
        existing = self._existing(cand.task_id)
        for meta, _ in existing:
            if sorted(meta.target_files) == sorted(cand.target_files) and meta.category == cand.category:
                return f"same target files and category as {meta.task_id}"
        if existing:
            from sklearn.feature_extraction.text import TfidfVectorizer  # lazy: sklearn import costs ~3s
            from sklearn.metrics.pairwise import cosine_similarity
            matrix = TfidfVectorizer(stop_words="english").fit_transform([p for _, p in existing] + [cand.prompt_md])
            sims = cosine_similarity(matrix[-1], matrix[:-1])[0]
            best = int(sims.argmax())
            if sims[best] > self.threshold:
                return f"prompt TF-IDF similarity {sims[best]:.2f} with {existing[best][0].task_id}"
        return None

    def save(
        self,
        cand: Candidate,
        metadata: TaskMetadata,
        base_commit: str = "unknown",
        created_with: Optional[Dict[str, str]] = None,
        seed: Optional[int] = None,
    ) -> Path:
        target = self.dir / cand.task_id
        if target.exists():
            shutil.rmtree(target)       # same id = same task regenerated: overwrite, keep runs idempotent
        target.mkdir(parents=True)
        prompt_text = cand.prompt_md if cand.prompt_md.endswith("\n") else cand.prompt_md + "\n"
        (target / self.layout.instruction_file).write_text(prompt_text, encoding="utf-8", newline="\n")
        if self.layout.write_prompt_alias and self.layout.prompt_alias_file != self.layout.instruction_file:
            (target / self.layout.prompt_alias_file).write_text(prompt_text, encoding="utf-8", newline="\n")
        (target / self.layout.solution_patch_file).write_text(cand.solution_patch if cand.solution_patch.endswith("\n") else cand.solution_patch + "\n", encoding="utf-8", newline="\n")
        (target / self.layout.test_file).write_text(cand.test_code, encoding="utf-8", newline="\n")
        if cand.setup_patch:
            (target / self.layout.setup_patch_file).write_text(cand.setup_patch, encoding="utf-8", newline="\n")
        (target / self.layout.metadata_json_file).write_text(metadata.model_dump_json(indent=2) + "\n", encoding="utf-8", newline="\n")
        cw = created_with or {"provider": "unknown", "model": "unknown"}
        toml_lines = [
            f"task_id = {json.dumps(metadata.task_id)}",
            f"repo = {json.dumps(metadata.repo)}",
            f"base_commit = {json.dumps(base_commit)}",
            f"track = {json.dumps(metadata.track.value)}",
            f"category = {json.dumps(metadata.category)}",
            f"difficulty = {json.dumps(metadata.difficulty.value)}",
            f"target_files = {json.dumps(metadata.target_files)}",
            f"seed = {int(seed) if seed is not None else 0}",
            *([f"bug_origin = {json.dumps(metadata.bug_origin)}"] if metadata.bug_origin else []),
            "",
            "[created_with]",
            f"provider = {json.dumps(str(cw.get('provider', 'unknown')))}",
            f"model = {json.dumps(str(cw.get('model', 'unknown')))}",
            "",
        ]
        (target / self.layout.metadata_toml_file).write_text("\n".join(toml_lines), encoding="utf-8", newline="\n")
        return target


def export_tasks(
    tasks_dir: Path,
    repo: Path,
    box,
    out_dir: Path,
    layout: str = "default",
    package_layout: Optional[PackageLayoutSettings] = None,
) -> Path:
    """Export the task bank to `out_dir/tasks.jsonl` (SWE-bench style) plus copied task folders."""
    import tomllib
    from src.analyzer import detect_test_dir
    from src.sandbox import make_diff, run_pytest
    from src.validators import load_task_dir

    lay = package_layout or PackageLayoutSettings()
    bank = TaskBank(tasks_dir, layout=lay)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    test_dir = detect_test_dir(repo)
    reg_targets = [test_dir] if test_dir and test_dir != "." else ()

    jsonl_lines: List[str] = []
    for task_dir in bank.task_dirs():
        meta = bank.load_metadata(task_dir)
        cand = load_task_dir(task_dir, layout=lay)
        toml_path = task_dir / lay.metadata_toml_file
        if not toml_path.exists():
            toml_path = task_dir / "task.toml"
        base_commit = "unknown"
        if toml_path.exists():
            base_commit = str(tomllib.loads(toml_path.read_text(encoding="utf-8")).get("base_commit", "unknown"))

        fail_to_pass: List[str] = []
        pass_to_pass: List[str] = []
        with box.workspace(repo, cand.setup_patch or None) as work:
            (work / "test_task.py").write_text(cand.test_code, encoding="utf-8", newline="\n")
            base_res = run_pytest(box, work, ["test_task.py"])
            reg_base = run_pytest(box, work, reg_targets, timeout_sec=box.regression_timeout_sec)
            if box.apply_patch(work, cand.solution_patch).ok:
                patched_res = run_pytest(box, work, ["test_task.py"])
                reg_patched = run_pytest(box, work, reg_targets, timeout_sec=box.regression_timeout_sec)
                fail_to_pass = sorted(
                    tid for tid, st in base_res.outcomes.items()
                    if st == "failed" and patched_res.outcomes.get(tid) == "passed"
                )
                pass_to_pass = sorted(
                    tid for tid, st in reg_base.outcomes.items()
                    if st == "passed" and reg_patched.outcomes.get(tid) == "passed"
                )

        record = {
            "instance_id": meta.task_id,
            "repo": meta.repo,
            "base_commit": base_commit,
            "problem_statement": cand.prompt_md,
            "patch": cand.solution_patch,
            "test_patch": make_diff("test_task.py", None, cand.test_code),
            "FAIL_TO_PASS": fail_to_pass,
            "PASS_TO_PASS": pass_to_pass,
            "layout": layout,
        }
        jsonl_lines.append(json.dumps(record, sort_keys=True))
        dest = out_dir / task_dir.name
        if dest.exists():
            shutil.rmtree(dest)
        shutil.copytree(task_dir, dest)

    out_jsonl = out_dir / "tasks.jsonl"
    out_jsonl.write_text("\n".join(jsonl_lines) + ("\n" if jsonl_lines else ""), encoding="utf-8", newline="\n")
    return out_jsonl
