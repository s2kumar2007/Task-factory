"""Task bank: tasks/<task_id>/{prompt.md, solution.patch, test_task.py, metadata.json[, bug.patch]} with a diversity filter."""
from __future__ import annotations

import shutil
from pathlib import Path
from typing import List, Optional, Tuple

from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.metrics.pairwise import cosine_similarity

from src.generator import Candidate
from src.schemas import TaskMetadata


class TaskBank:
    def __init__(self, tasks_dir: Path, similarity_threshold: float = 0.8) -> None:
        self.dir = Path(tasks_dir)
        self.threshold = similarity_threshold

    def task_dirs(self) -> List[Path]:
        return sorted(p for p in self.dir.glob("*") if (p / "metadata.json").exists())

    def load_metadata(self, task_dir: Path) -> TaskMetadata:
        return TaskMetadata.model_validate_json((task_dir / "metadata.json").read_text())

    def _existing(self, exclude_id: str) -> List[Tuple[TaskMetadata, str]]:
        return [(self.load_metadata(d), (d / "prompt.md").read_text()) for d in self.task_dirs() if d.name != exclude_id]

    def check_duplicate(self, cand: Candidate) -> Optional[str]:
        """Reason string if `cand` is a near-duplicate of a saved task, else None.
        Duplicate = same target files + same category, or TF-IDF cosine similarity of the prompts above the threshold."""
        existing = self._existing(cand.task_id)
        for meta, _ in existing:
            if sorted(meta.target_files) == sorted(cand.target_files) and meta.category == cand.category:
                return f"same target files and category as {meta.task_id}"
        if existing:
            matrix = TfidfVectorizer(stop_words="english").fit_transform([p for _, p in existing] + [cand.prompt_md])
            sims = cosine_similarity(matrix[-1], matrix[:-1])[0]
            best = int(sims.argmax())
            if sims[best] > self.threshold:
                return f"prompt TF-IDF similarity {sims[best]:.2f} with {existing[best][0].task_id}"
        return None

    def save(self, cand: Candidate, metadata: TaskMetadata) -> Path:
        target = self.dir / cand.task_id
        if target.exists():
            shutil.rmtree(target)       # same id = same task regenerated: overwrite, keep runs idempotent
        target.mkdir(parents=True)
        (target / "prompt.md").write_text(cand.prompt_md if cand.prompt_md.endswith("\n") else cand.prompt_md + "\n", encoding="utf-8", newline="\n")
        (target / "solution.patch").write_text(cand.solution_patch if cand.solution_patch.endswith("\n") else cand.solution_patch + "\n", encoding="utf-8", newline="\n")
        (target / "test_task.py").write_text(cand.test_code, encoding="utf-8", newline="\n")
        if cand.setup_patch:
            (target / "bug.patch").write_text(cand.setup_patch, encoding="utf-8", newline="\n")
        (target / "metadata.json").write_text(metadata.model_dump_json(indent=2) + "\n", encoding="utf-8", newline="\n")
        return target
