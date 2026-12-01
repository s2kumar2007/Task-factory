"""Pydantic models for everything that crosses a boundary: LLM JSON, repo index, task metadata, results."""
from __future__ import annotations

import json
import os
import re
from enum import Enum
from pathlib import Path
from typing import Any, Dict, List, Optional

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator


class Track(str, Enum):
    A = "A"
    B = "B"


class Difficulty(str, Enum):
    easy = "easy"
    medium = "medium"
    hard = "hard"


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


# ----------------------------------------------------------------------------- LLM bundles
class TaskBundle(Strict):
    """Track A: what the LLM must return (either solution_patch or solution_files)."""

    prompt_md: str = Field(min_length=60)
    solution_patch: Optional[str] = None
    solution_files: Optional[Dict[str, str]] = None
    test_code: str

    @field_validator("solution_patch")
    @classmethod
    def _looks_like_diff(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        if not (re.search(r"^--- ", value, re.M) and re.search(r"^\+\+\+ ", value, re.M) and re.search(r"^@@ ", value, re.M)):
            raise ValueError("solution_patch must be a unified diff (needs ---, +++ and @@ lines)")
        return value

    @field_validator("solution_files")
    @classmethod
    def _valid_solution_files(cls, value: Optional[Dict[str, str]]) -> Optional[Dict[str, str]]:
        if value is None:
            return None
        if not value:
            raise ValueError("solution_files must not be empty")
        for k in value:
            if not isinstance(k, str) or not k.strip():
                raise ValueError("solution_files keys must be non-empty relative paths")
        return value

    @model_validator(mode="after")
    def _require_patch_or_files(self) -> "TaskBundle":
        if self.solution_patch is None and self.solution_files is None:
            raise ValueError("must provide either solution_patch or solution_files")
        return self

    @field_validator("test_code")
    @classmethod
    def _has_tests(cls, value: str) -> str:
        if not re.search(r"^def test_\w+", value, re.M):
            raise ValueError("test_code must define at least one top-level test_ function")
        return value


class BugReportBundle(Strict):
    """Track B: the LLM writes the bug report and the test; the patch comes from the mutator."""

    prompt_md: str = Field(min_length=60)
    test_code: str

    @field_validator("test_code")
    @classmethod
    def _has_tests(cls, value: str) -> str:
        if not re.search(r"^def test_\w+", value, re.M):
            raise ValueError("test_code must define at least one top-level test_ function")
        return value


class BugInjectionBundle(Strict):
    """Track B (LLM bug injector): the LLM returns the buggy file content and an internal description."""

    buggy_source: str = Field(min_length=10)
    bug_description: str = Field(min_length=10)


class LLMOutputError(ValueError):
    """The model's reply was not valid JSON or did not match the schema."""


def parse_llm_json(text: str) -> Dict[str, Any]:
    """Extract a JSON object from a model reply (tolerates ``` fences and surrounding prose)."""
    cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip())
    start, end = cleaned.find("{"), cleaned.rfind("}")
    if start == -1 or end <= start:
        raise LLMOutputError("no JSON object found in model reply")
    try:
        data = json.loads(cleaned[start : end + 1])
    except json.JSONDecodeError as exc:
        raise LLMOutputError(f"invalid JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise LLMOutputError("model reply must be a JSON object")
    return data


def validate_bundle(data: Dict[str, Any], model_cls: type = TaskBundle):
    """Strictly validate a decoded LLM reply; raises LLMOutputError with a readable message."""
    try:
        return model_cls.model_validate(data)
    except ValidationError as exc:
        problems = "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors())
        raise LLMOutputError(f"schema validation failed: {problems}") from exc


# ----------------------------------------------------------------------------- repo index
class FunctionInfo(BaseModel):
    name: str
    qualname: str
    signature: str
    params: List[str]
    docstring: Optional[str] = None
    lineno: int
    end_lineno: int


class ClassInfo(BaseModel):
    name: str
    docstring: Optional[str] = None
    lineno: int
    methods: List[FunctionInfo]


class ModuleInfo(BaseModel):
    path: str                       # relative to the repo, e.g. pkg/mod.py
    module: str                     # dotted name, e.g. pkg.mod
    docstring: Optional[str] = None
    imports: List[str]
    functions: List[FunctionInfo]
    classes: List[ClassInfo]
    line_count: int
    excluded: bool = False
    exclusion_reason: Optional[str] = None


class BaselineResult(BaseModel):
    passed: int
    failed: int
    errors: int
    failing_test_files: List[str]
    excluded_modules: List[str]

    @property
    def ok(self) -> bool:
        return self.failed == 0 and self.errors == 0


class RepoIndex(BaseModel):
    repo: str
    modules: List[ModuleInfo]
    packages: List[str] = Field(default_factory=list)
    test_dir: Optional[str] = None
    baseline: Optional[BaselineResult] = None

    def usable_modules(self) -> List[ModuleInfo]:
        return [m for m in self.modules if not m.excluded and (m.functions or m.classes)]

    def summary(self, only_usable: bool = True) -> str:
        """Compact text view of signatures, used inside LLM prompts."""
        lines: List[str] = []
        for mod in self.usable_modules() if only_usable else self.modules:
            lines.append(f"# {mod.path}: {mod.docstring or ''}".rstrip())
            lines += [f"def {f.name}{f.signature}" for f in mod.functions]
            for cls in mod.classes:
                lines.append(f"class {cls.name}:")
                lines += [f"    def {m.name}{m.signature}" for m in cls.methods]
        return "\n".join(lines)


# ----------------------------------------------------------------------------- task metadata
class ValidationInfo(BaseModel):
    gate_1_base_fail: Optional[bool] = None
    gate_2_patch_pass: Optional[bool] = None
    gate_3_regression_pass: Optional[bool] = None
    repair_attempts_used: int = 0
    execution_time_sec: float = 0.0
    mutation_score: Optional[float] = None
    flaky_runs_identical: Optional[bool] = None
    interface_check_passed: Optional[bool] = None


class TaskMetadata(BaseModel):
    task_id: str
    repo: str
    base_commit: str = "unknown"
    track: Track
    difficulty: Difficulty
    category: str
    target_files: List[str]
    provider: str = "unknown"
    model: str = "unknown"
    bug_origin: Optional[str] = None
    validation: ValidationInfo


# ----------------------------------------------------------------------------- evaluation
class EvalRecord(BaseModel):
    task_id: str
    model: str
    track: Track
    difficulty: Difficulty
    passed: bool
    failure_type: Optional[str] = None   # patch_apply_error | forbidden_path | empty_patch | hidden_test_failure | regression_failure | timeout | model_error


# ----------------------------------------------------------------------------- settings
class SandboxSettings(BaseModel):
    mode: str = "auto"
    image: str = "coding-task-factory-sandbox"
    timeout_sec: float = 15
    memory: str = "512m"


class LLMSettings(BaseModel):
    provider: str = "mock"
    model: Optional[str] = None
    cache: bool = True
    price_per_1m_tokens: Dict[str, Dict[str, float]] = Field(default_factory=dict)


class GenerationSettings(BaseModel):
    n_per_track: int = 10
    max_repair_attempts: int = 2
    max_prompt_chars: int = 24000
    track_b_mode: str = "mixed"


class ValidationSettings(BaseModel):
    flaky_runs: int = 3
    mutation_count: int = 10
    min_mutation_score: float = 0.5


class BankSettings(BaseModel):
    similarity_threshold: float = 0.8


class RepoSourceSettings(BaseModel):
    allowed_hosts: List[str] = Field(default_factory=lambda: ["github.com", "gitlab.com"])
    max_repo_mb: int = 200
    clone_timeout_sec: float = 120


class PackageLayoutSettings(BaseModel):
    instruction_file: str = "instruction.md"
    write_prompt_alias: bool = True
    prompt_alias_file: str = "prompt.md"
    solution_patch_file: str = "solution.patch"
    test_file: str = "test_task.py"
    setup_patch_file: str = "bug.patch"
    metadata_json_file: str = "metadata.json"
    metadata_toml_file: str = "task.toml"


class Settings(BaseModel):
    repo: str = ""
    tasks_dir: str = "tasks"
    results_dir: str = "results"
    logs_dir: str = "logs"
    seed: int = 42
    sandbox: SandboxSettings = SandboxSettings()
    llm: LLMSettings = LLMSettings()
    generation: GenerationSettings = GenerationSettings()
    validation: ValidationSettings = ValidationSettings()
    bank: BankSettings = BankSettings()
    repo_source: RepoSourceSettings = RepoSourceSettings()
    package_layout: PackageLayoutSettings = PackageLayoutSettings()


ROOT = Path(__file__).resolve().parents[1]


def load_settings(path: Optional[Path] = None) -> Settings:
    """Load config/settings.yaml; LLM_PROVIDER / LLM_MODEL environment variables override the llm section."""
    path = path or ROOT / "config" / "settings.yaml"
    data = yaml.safe_load(path.read_text()) if path.exists() else {}
    settings = Settings.model_validate(data or {})
    if os.environ.get("LLM_PROVIDER"):
        settings.llm.provider = os.environ["LLM_PROVIDER"].lower()
    if os.environ.get("LLM_MODEL"):
        settings.llm.model = os.environ["LLM_MODEL"]
    if os.environ.get("LLM_CACHE", "").strip().lower() in ("0", "false", "no"):
        settings.llm.cache = False
    return settings
