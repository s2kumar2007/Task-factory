"""Multi-language task factory (TypeScript/vitest and C++/CMake+ctest) producing Harbor 0.25 task packages.

Pipeline for one repository (all builds and test runs happen inside Docker, in the task's own environment image):

  1. resolve   clone the repository at a release tag, record the full 40-character commit
  2. baseline  build the environment image; run the existing suite twice; stable passes become PASS_TO_PASS candidates
  3. ideate    the LLM reads an outline of the source tree and proposes distinct feature / behaviour-change ideas
  4. implement per idea, the LLM writes instruction.md, the reference solution (exact search/replace edits) and tests
  5. validate  in Docker: feature tests on the base commit -> apply solution -> build -> feature tests + full suite
               accept only if >= 3 feature tests fail before and pass after, and no stable existing test breaks;
               otherwise the failure log goes back to the LLM (repair loop)
  6. novelty   identifiers the solution introduces must not already exist upstream (latest default branch)
  7. mutation  deliberately broken variants of the solution must be caught by the feature tests; flakiness re-run
  8. export    Harbor package (instruction.md, task.toml, environment/, solution/, tests/ incl. fail_to_pass.json and
               pass_to_pass.json), then `harbor run` nop (expect 0.0) and oracle (expect 1.0)
"""
from __future__ import annotations

import concurrent.futures as cf
import difflib
import hashlib
import json
import random
import re
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from src.generator import edits_to_patch
from src.llm import LLMClient, LLMError
from src.polyglot.profiles import Profile
from src.schemas import ROOT, LLMOutputError

ASSETS = ROOT / "src" / "harbor_assets"
WORKSPACE = ROOT / "workspace"
Echo = Callable[[str], None]

CATEGORIES = [
    "new-api",            # a new public function / method / class
    "new-option",         # a new parameter or option on an existing API
    "behaviour-change",   # existing behaviour deliberately changes (new rule, new default, stricter/looser handling)
    "validation-rule",    # a new check / constraint with its own error reporting
    "output-format",      # new serialisation / formatting / error-message behaviour
    "interaction",        # composition of existing features (e.g. a new combinator, a new hook between components)
]


class FactoryError(RuntimeError):
    pass


# ============================================================================= helpers
def _run(argv: List[str], cwd: Optional[Path] = None, timeout: float = 600, check: bool = True) -> subprocess.CompletedProcess:
    proc = subprocess.run(argv, cwd=cwd, capture_output=True, text=True, timeout=timeout, encoding="utf-8", errors="replace")
    if check and proc.returncode != 0:
        raise FactoryError(f"{' '.join(argv[:4])}... failed:\n{(proc.stderr or proc.stdout)[-2000:]}")
    return proc


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def _read_json(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def _tail(path: Path, n: int = 4000) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")[-n:]
    except OSError:
        return ""


def _slug(text: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return s[:48].strip("-") or "task"


class FallbackLLM:
    """Several LLM clients tried in order: a provider/network failure on one moves the call to the next.
    Remembers (per thread) which client produced the last reply, so task metadata names the real author."""

    def __init__(self, clients: Sequence[LLMClient]) -> None:
        if not clients:
            raise ValueError("at least one LLM client is required")
        self.clients = list(clients)
        self._local = threading.local()

    @property
    def name(self) -> str:
        return " -> ".join(c.name for c in self.clients)

    @property
    def last(self) -> LLMClient:
        return getattr(self._local, "client", self.clients[0])

    def complete_json(self, kind: str, system: str, user: str, context: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        errors = []
        for client in self.clients:
            try:
                reply = client.complete_json(kind, system, user, context or {})
                self._local.client = client
                return reply
            except (LLMError, LLMOutputError) as exc:   # provider down / quota / network / truncated reply
                errors.append(f"{client.name}: {str(exc)[:160]}")
        if errors and all("could not" in e or "JSON" in e for e in errors):
            raise LLMOutputError("every provider returned unusable output: " + " | ".join(errors))
        raise LLMError("all LLM providers failed: " + " | ".join(errors))

    @property
    def stats(self) -> Dict[str, Any]:
        return {c.name: dict(c.stats, model=getattr(c.provider, "model", c.name)) for c in self.clients}


def model_of(client: LLMClient) -> Tuple[str, str]:
    return client.provider.name, str(getattr(client.provider, "model", client.name))


# ============================================================================= 1. repository
def resolve_repo(p: Profile, echo: Echo = print) -> Tuple[Path, str]:
    """Clean checkout of the profile's release tag in workspace/; returns (path, 40-char commit)."""
    dest = WORKSPACE / p.owner_name.replace("/", "__")
    if not (dest / ".git").exists():
        echo(f"  cloning {p.url} @ {p.ref} ...")
        WORKSPACE.mkdir(parents=True, exist_ok=True)
        _run(["git", "clone", "-q", "--depth", "1", "--branch", p.ref, p.url, str(dest)], timeout=900)
    else:
        if _run(["git", "rev-parse", "-q", "--verify", f"refs/tags/{p.ref}"], cwd=dest, check=False).returncode != 0:
            _run(["git", "fetch", "-q", "--depth", "1", "origin", "tag", p.ref], cwd=dest, timeout=900)
        _run(["git", "checkout", "-q", "-f", p.ref], cwd=dest)
        _run(["git", "clean", "-fdq"], cwd=dest)
    commit = _run(["git", "rev-parse", "HEAD"], cwd=dest).stdout.strip()
    if not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise FactoryError(f"could not resolve {p.ref} to a commit")
    return dest, commit


def upstream_checkout(p: Profile, echo: Echo = print) -> Optional[Path]:
    """Shallow checkout of the latest default branch, used to prove generated features do not exist upstream."""
    dest = WORKSPACE / (p.owner_name.replace("/", "__") + "__upstream")
    try:
        if (dest / ".git").exists():
            _run(["git", "pull", "-q", "--depth", "1"], cwd=dest, timeout=600, check=False)
        else:
            echo("  cloning the upstream default branch for the novelty check ...")
            _run(["git", "clone", "-q", "--depth", "1", p.url, str(dest)], timeout=900)
        return dest
    except (FactoryError, subprocess.SubprocessError, OSError) as exc:
        echo(f"  [warn] upstream checkout unavailable ({exc}); novelty check skipped")
        return None


# ============================================================================= 2. docker environment
class Env:
    """The task's environment image, built from the generated Dockerfile, and a runner for scripts inside it."""

    def __init__(self, p: Profile, commit: str, cache_dir: Path, echo: Echo = print) -> None:
        self.p, self.commit, self.echo = p, commit, echo
        self.dockerfile = p.dockerfile(p, commit)
        digest = hashlib.sha1(self.dockerfile.encode()).hexdigest()[:12]
        self.tag = f"ctf-env-{p.key}:{digest}"
        self.ctx = cache_dir / "env_context"
        _write(self.ctx / "Dockerfile", self.dockerfile)

    def build(self) -> None:
        if _run(["docker", "image", "inspect", self.tag], check=False).returncode == 0:
            return
        self.echo(f"  building environment image {self.tag} ({self.p.owner_name}@{self.commit[:12]}) ...")
        t = time.time()
        proc = _run(["docker", "build", "-t", self.tag, str(self.ctx)], timeout=3600, check=False)
        if proc.returncode != 0:
            raise FactoryError(f"environment image build failed:\n{(proc.stderr or proc.stdout)[-3000:]}")
        self.echo(f"  environment image ready in {time.time() - t:.0f}s")

    def run(self, script: str, work: Path, timeout: float = 1800) -> str:
        """Run `script` (bash) in a fresh container; `work` is mounted read-write at /work. No network."""
        work = Path(work).resolve()
        _write(work / "run.sh", "set -u\n" + script + "\n")
        argv = ["docker", "run", "--rm", "--network", "none", f"--memory={self.p.memory_mb}m",
                "-v", f"{work}:/work", self.tag, "bash", "/work/run.sh"]
        try:
            proc = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, encoding="utf-8", errors="replace")
            return proc.stdout + proc.stderr
        except subprocess.TimeoutExpired:
            return "TIMEOUT"


def stage_assets(work: Path, p: Profile) -> None:
    work.mkdir(parents=True, exist_ok=True)
    shutil.copy2(ASSETS / "poly_reward.py", work / "poly_reward.py")
    for a in p.extra_assets:
        shutil.copy2(ASSETS / a, work / a)


def load_outcomes(folder: Path, names: Sequence[str]) -> Dict[str, str]:
    out: Dict[str, str] = {}
    for n in names:
        out.update(_read_json(folder / n, {}))
    return out


def baseline(env: Env, cache_dir: Path, echo: Echo = print, runs: int = 2) -> Dict[str, Any]:
    """Run the existing suite `runs` times at the base commit; stable passes are PASS_TO_PASS candidates."""
    path = cache_dir / f"baseline-{env.tag.split(':')[1]}.json"
    cached = _read_json(path, None)
    if cached:
        echo(f"  baseline (cached): {len(cached['stable_pass'])} stable passing tests at {env.commit[:12]}")
        return cached
    p = env.p
    results: List[Dict[str, str]] = []
    for i in range(runs):
        work = cache_dir / "baseline" / f"run{i}"
        if work.exists():
            shutil.rmtree(work)
        stage_assets(work, p)
        t = time.time()
        env.run(p.fmt(p.regression_sh, "/work", "/work/out"), work)
        res = load_outcomes(work / "out", p.regression_outputs)
        echo(f"  baseline run {i + 1}/{runs}: {sum(s == 'passed' for s in res.values())}/{len(res)} passed "
             f"in {time.time() - t:.0f}s")
        results.append(res)
    if not results or not results[0]:
        raise FactoryError("the existing test suite produced no results at the base commit")
    stable = sorted(t for t in results[0] if all(r.get(t) == "passed" for r in results))
    flaky = sorted(t for t in results[0] if t not in stable and any(r.get(t) == "passed" for r in results))
    failing = sorted(t for t in results[0] if all(r.get(t) != "passed" for r in results))
    data = {"commit": env.commit, "image": env.tag, "runs": runs, "total": len(results[0]),
            "stable_pass": stable, "flaky": flaky, "failing": failing}
    _write(path, json.dumps(data, indent=1))
    if failing:
        echo(f"  [warn] {len(failing)} existing tests fail at the base commit (excluded): {failing[:3]}")
    if flaky:
        echo(f"  [info] {len(flaky)} flaky existing tests excluded from PASS_TO_PASS: {flaky[:3]}")
    return data


# ============================================================================= 3. ideation
SYSTEM_IDEATE = """You are a staff software engineer who designs realistic feature-development tasks used to evaluate AI coding agents.
You are given an outline of a real open-source repository at a fixed release commit. Propose feature tasks a maintainer
could plausibly accept: NEW features or DELIBERATE CHANGES to existing behaviour. Never propose bug fixes, refactors,
documentation, performance work or anything that already exists in the repository. Reply with JSON only."""


def outline(repo: Path, p: Profile, max_chars: int = 60000) -> str:
    rows = []
    for rel in p.source_files(repo):
        text = (repo / rel).read_text(encoding="utf-8", errors="replace")
        if p.language == "TypeScript":
            names = re.findall(r"^export (?:declare )?(?:abstract )?(?:const|function|class|interface|type) (\w+)", text, re.M)
        else:
            names = re.findall(r"^\s*(?:class|struct|enum)\s+(?:JSON_API\s+)?(\w+)", text, re.M)
            names += re.findall(r"^\s+(?:static\s+|virtual\s+)?[\w:<>&*\s]+?\b(\w+)\(", text, re.M)[:80]
        uniq = list(dict.fromkeys(n for n in names if len(n) > 2))
        rows.append(f"- {rel} ({text.count(chr(10))} lines): {', '.join(uniq[:70])}")
    out = "\n".join(rows)
    return out[:max_chars]


def ideate(llm: "FallbackLLM | LLMClient", repo: Path, p: Profile, commit: str, n: int, echo: Echo = print,
           avoid: Optional[List[Dict[str, Any]]] = None) -> List[Dict[str, Any]]:
    avoid_txt = ""
    if avoid:
        lines = "\n".join(f"- {a.get('slug', '')}: {a.get('title', '')}" for a in avoid)
        avoid_txt = f"""
These ideas were already tried; propose DIFFERENT ones (other functions, other behaviour):
{lines}
Several earlier ideas failed because the tests did not match the implementation. Prefer smaller, sharply specified
features whose expected results are easy to compute exactly.
"""
    readme = ""
    for name in ("README.md", "packages/zod/README.md"):
        if (repo / name).exists():
            readme = (repo / name).read_text(encoding="utf-8", errors="replace")[:6000]
            break
    user = f"""Repository: {p.owner_name} ({p.language}, tests run with {p.test_runner}) at commit {commit}.

README (excerpt):
{readme}

Source files you may modify, with the public names they declare:
{outline(repo, p)}

Propose {n} feature tasks. Requirements for EACH idea:
- A new feature or a deliberate behaviour change that does not exist yet (check the names above). Not a bug fix.
- Realistic for people who depend on this library; a maintainer could accept it.
- Implementable by changing 20-200 lines in 1-3 of the listed source files (no new dependencies, no build-system changes).
- Fully testable with deterministic {p.test_runner} tests through the public API (no network, files, clocks or randomness).
- Precisely specified observable behaviour, including edge cases and error behaviour.
Variation across the set (this is checked): the ideas must differ in behaviour, rules or interactions, not just names.
Use each category at most twice: {', '.join(CATEGORIES)}. No two ideas may change the same function or method.
{avoid_txt}
Return JSON: {{"ideas": [{{"slug": "kebab-case-id", "title": "...", "category": "<one of the categories>",
"target_files": ["<path from the list>", ...], "behaviour": "precise description of the new behaviour, API signature, edge cases",
"why_realistic": "one sentence"}}]}}"""
    raw = llm.complete_json("ideate", SYSTEM_IDEATE, user, {"repo": p.key})
    ideas = raw.get("ideas") if isinstance(raw, dict) else None
    if not isinstance(ideas, list) or not ideas:
        raise FactoryError(f"ideation returned no ideas: {str(raw)[:400]}")
    known = set(p.source_files(repo))
    clean: List[Dict[str, Any]] = []
    for idea in ideas:
        if not isinstance(idea, dict) or not idea.get("title"):
            continue
        targets = [t for t in idea.get("target_files", []) if t in known]
        if not targets:
            echo(f"  [idea dropped] {idea.get('title')}: no valid target file")
            continue
        idea["target_files"] = targets[:3]
        idea["slug"] = _slug(str(idea.get("slug") or idea["title"]))
        if idea.get("category") not in CATEGORIES:
            idea["category"] = "new-api"
        if any(_similar(idea, c) for c in clean):
            echo(f"  [idea dropped] {idea['title']}: too similar to an earlier idea")
            continue
        clean.append(idea)
    return clean


def _similar(a: Dict[str, Any], b: Dict[str, Any], threshold: float = 0.72) -> bool:
    ta = f"{a.get('title')} {a.get('behaviour')}".lower()
    tb = f"{b.get('title')} {b.get('behaviour')}".lower()
    return a.get("slug") == b.get("slug") or difflib.SequenceMatcher(None, ta, tb).ratio() > threshold


# ============================================================================= 4. implementation
SYSTEM_IMPLEMENT = """You are a senior {language} engineer. You turn a feature idea into a complete, verifiable coding task for an AI agent:
1. instruction_md: the requirement document the agent will receive (it is the ONLY thing the agent sees).
2. solution_edits: the reference implementation as exact search/replace edits on the repository's source files.
3. test_code: hidden feature tests that fail on the unmodified repository and pass with the reference implementation.
Reply with JSON only."""

IMPLEMENT_FORMAT = """Return JSON with exactly these keys:
{{
  "title": "short task title",
  "instruction_md": "Markdown. Sections: # <title>, ## Background, ## Requirements (numbered, precise), ## API (exact signatures / option names the tests use), ## Examples, ## Edge cases and errors. Describe behaviour, not implementation. Never mention hidden tests, test file names or the reference solution.",
  "solution_edits": [{{"path": "<repo-relative source path>", "search": "<exact text copied verbatim from the file, unique in it, a few whole lines>", "replace": "<new text>"}}],
  "test_code": "<the complete test file>"
}}
Rules for solution_edits: copy `search` character-for-character from the files shown (including indentation); keep each
edit small; several edits per file are fine. {new_files} Never edit test files, build files or lock files.
Every public name, option and error message the tests rely on MUST be specified in instruction_md.

{test_rules}"""


def _context_files(repo: Path, p: Profile, idea: Dict[str, Any], budget: int = 360000) -> str:
    parts, used = [], 0
    for rel in idea.get("target_files", []):
        text = (repo / rel).read_text(encoding="utf-8", errors="replace")
        if used + len(text) > budget:
            text = text[: max(0, budget - used)] + "\n... [truncated]"
        used += len(text)
        parts.append(f"=== FILE: {rel} ===\n{text}")
    for rel in p.example_tests[:1]:
        f = repo / rel
        if f.exists():
            ex = "\n".join(f.read_text(encoding="utf-8", errors="replace").splitlines()[:140])
            parts.append(f"=== EXISTING TEST (style reference, read-only): {rel} ===\n{ex}")
    return "\n\n".join(parts)


def implement_prompt(repo: Path, p: Profile, idea: Dict[str, Any]) -> Tuple[str, str]:
    system = SYSTEM_IMPLEMENT.format(language=p.language)
    new_files = ("You may create a new source file with search = \"\" if really needed."
                 if p.allow_new_files else "Do not create new source files (the build lists its sources explicitly).")
    user = f"""Repository: {p.owner_name} ({p.language}). Tests run with {p.test_runner}.

Feature idea ({idea.get('category')}): {idea.get('title')}
{idea.get('behaviour')}

{_context_files(repo, p, idea)}

{IMPLEMENT_FORMAT.format(new_files=new_files, test_rules=p.test_rules)}"""
    return system, user


def repair_prompt(prev: Dict[str, Any], problem: str, logs: str) -> str:
    return f"""Your previous answer was checked by building the repository and running the tests in Docker. It was rejected.

Problem: {problem}

Logs (tail):
{logs[-7000:]}

Your previous answer:
{json.dumps(prev, indent=1)[:60000]}

Fix the problem and return the COMPLETE corrected JSON in the same format (title, instruction_md, solution_edits, test_code).
Edits are applied to the ORIGINAL unmodified files, so `search` must still be copied from the original files shown earlier."""


# ============================================================================= 5. validation
@dataclass
class Verdict:
    ok: bool
    stage: str
    problem: str = ""
    logs: str = ""
    f2p: List[str] = field(default_factory=list)
    p2p: List[str] = field(default_factory=list)
    feature_total: int = 0
    seconds: float = 0.0


def make_patch(repo: Path, p: Profile, bundle: Dict[str, Any]) -> str:
    edits = bundle.get("solution_edits")
    if not isinstance(edits, list) or not edits:
        raise LLMOutputError("solution_edits must be a non-empty list")
    for e in edits:
        path = str(e.get("path", "")) if isinstance(e, dict) else ""
        if p.is_forbidden(path):
            raise LLMOutputError(f"solution may not modify {path} (tests, build output or excluded folders)")
        if not p.allow_new_files and not (repo / path).exists():
            raise LLMOutputError(f"{path} does not exist; this repository does not accept new source files")
    return edits_to_patch(repo, edits)


def _feature_failures(out: Path, p: Profile, outcomes: Dict[str, str]) -> str:
    """Failure messages of feature tests, for the repair prompt."""
    raw = out / "suite_raw.json"
    if p.language == "TypeScript" and raw.exists():
        msgs = []
        for res in _read_json(raw, {}).get("testResults", []):
            if "task-feature" not in str(res.get("name")):
                continue
            if res.get("message"):
                msgs.append(str(res["message"])[:1500])
            for a in res.get("assertionResults", []):
                if a.get("status") != "passed":
                    msgs.append(f"{a.get('fullName')}: {' '.join(a.get('failureMessages') or [])[:900]}")
        return "\n".join(msgs)[-6000:]
    return _tail(out / "feature_compile.log", 3000) + "\n" + _tail(out / "feature.log", 3000)


def _regression_failures(out: Path, p: Profile, broken: List[str]) -> str:
    raw = out / "suite_raw.json"
    if p.language == "TypeScript" and raw.exists():
        want = set(broken)
        msgs = []
        for res in _read_json(raw, {}).get("testResults", []):
            rel = str(res.get("name", "")).replace("/app/", "", 1)
            if res.get("status") == "failed" and not res.get("assertionResults"):
                msgs.append(f"{rel}: {str(res.get('message'))[:800]}")
            for a in res.get("assertionResults", []):
                if f"{rel} > {a.get('fullName')}" in want:
                    msgs.append(f"{rel} > {a.get('fullName')}: {' '.join(a.get('failureMessages') or [])[:700]}")
        return "\n".join(msgs[:12])
    return _tail(out / "ctest.log", 2500) + "\n" + _tail(out / "units.log", 2500)


def validate(env: Env, p: Profile, work: Path, patch: str, test_code: str, stable_pass: Sequence[str]) -> Verdict:
    """Base run -> apply -> build -> feature tests + full suite, all in one fresh container."""
    t0 = time.time()
    if work.exists():
        shutil.rmtree(work)
    stage_assets(work, p)
    _write(work / "solution.patch", patch if patch.endswith("\n") else patch + "\n")
    _write(work / p.feature_file, test_code)
    script = f"""cd /app; mkdir -p /work/base /work/out
{p.fmt(p.feature_sh, '/work', '/work/base')}
echo apply > /work/stage
git apply --whitespace=nowarn /work/solution.patch > /work/out/apply.log 2>&1 || exit 0
echo build > /work/stage
( {p.fmt(p.build_sh, '/work', '/work/out')} ) || exit 0
echo suite > /work/stage
{p.fmt(p.suite_sh, '/work', '/work/out')}
echo done > /work/stage
"""
    console = env.run(script, work)
    stage = _tail(work / "stage", 50).strip() or "start"
    out = work / "out"
    v = Verdict(ok=False, stage=stage, seconds=0.0)
    if console == "TIMEOUT":
        v.problem, v.logs = "the build/test run timed out (infinite loop or very slow tests?)", ""
    elif stage == "apply":
        v.problem, v.logs = "the solution patch does not apply to the original files", _tail(out / "apply.log")
    elif stage == "build":
        v.problem, v.logs = "the repository does not build with the solution applied", _tail(out / "build.log", 6000)
    elif stage != "done":
        v.problem, v.logs = f"the run stopped during '{stage}'", console[-4000:]
    else:
        base = load_outcomes(work / "base", ["feature.json"])
        after = load_outcomes(out, p.suite_outputs)
        feats = {t: s for t, s in after.items() if t.startswith(p.feature_prefix)}
        v.feature_total = len(feats)
        failing = sorted(t for t, s in feats.items() if s != "passed")
        broken = sorted(t for t in stable_pass if after.get(t) != "passed")
        v.f2p = sorted(t for t, s in feats.items() if s == "passed" and base.get(t) != "passed")
        v.p2p = sorted(t for t in stable_pass if after.get(t) == "passed")
        if len(feats) == 0 or any(t.endswith("<file load>") for t in feats):
            v.problem = "the feature test file did not compile/load with the solution applied"
            v.logs = _feature_failures(out, p, after)
        elif failing:
            v.problem = f"{len(failing)} of {len(feats)} feature tests fail WITH the solution applied: {failing[:6]}"
            v.logs = _feature_failures(out, p, after)
        elif broken:
            v.problem = (f"the solution breaks {len(broken)} existing tests (behaviour changes must keep the rest of "
                         f"the suite green): {broken[:8]}")
            v.logs = _regression_failures(out, p, broken)
        elif len(v.f2p) < 3:
            passing_base = sorted(t for t, s in base.items() if s == "passed")
            v.problem = (f"only {len(v.f2p)} feature tests fail on the unmodified repository; at least 3 must exercise the "
                         f"new behaviour. Tests that already pass without the feature: {passing_base[:8]}")
        else:
            v.ok = True
    v.seconds = time.time() - t0
    return v


# ============================================================================= 6. novelty (not upstream)
def new_identifiers(patch: str, repo: Path, p: Profile) -> List[str]:
    added = "\n".join(l[1:] for l in patch.splitlines() if l.startswith("+") and not l.startswith("+++"))
    added = re.sub(r"(//[^\n]*|/\*.*?\*/)", " ", added, flags=re.S)
    added = re.sub(r"\"(?:\\.|[^\"\\])*\"|'(?:\\.|[^'\\])*'|`[^`]*`", " ", added)
    words = set(re.findall(r"\b[A-Za-z_][A-Za-z0-9_]{5,}\b", added))
    base_text = "\n".join((repo / f).read_text(encoding="utf-8", errors="replace") for f in p.source_files(repo))
    return sorted(w for w in words if not re.search(rf"\b{re.escape(w)}\b", base_text))


def novelty(patch: str, repo: Path, upstream: Optional[Path], p: Profile) -> Dict[str, Any]:
    idents = new_identifiers(patch, repo, p)
    if upstream is None:
        return {"checked": False, "new_identifiers": idents, "found_upstream": []}
    up_text = "\n".join((upstream / f).read_text(encoding="utf-8", errors="replace") for f in p.source_files(upstream))
    found = [w for w in idents if re.search(rf"\b{re.escape(w)}\b", up_text)]
    return {"checked": True, "new_identifiers": idents, "found_upstream": found}


# ============================================================================= 7. mutation testing + flakiness
_MUTATIONS: List[Tuple[str, str]] = [
    (r"===", "!=="), (r"!==", "==="), (r"(?<![=!<>])==(?!=)", "!="), (r"!=(?!=)", "=="),
    (r"<=", "<"), (r">=", ">"), (r"(?<![<=-])<(?![<=])", "<="), (r"(?<![>=-])>(?![>=])", ">="),
    (r"&&", "||"), (r"\|\|", "&&"), (r"\btrue\b", "false"), (r"\bfalse\b", "true"),
    (r"(?<=[\w)\]] )\+(?= [\w(])", "-"), (r"(?<=[\w)\]] )-(?= [\w(])", "+"),
    (r"(?<![\w.])(\d+)(?![\w.])", "INC"), (r"\breturn ([^;]+);", "NEGRET"),
]


def make_mutants(patch: str, k: int, seed: int) -> List[Dict[str, Any]]:
    """Mutants = the solution patch with ONE added line altered (line counts unchanged, so the diff stays valid)."""
    lines = patch.split("\n")
    sites: List[Tuple[int, str, str]] = []
    current_file = ""
    for i, line in enumerate(lines):
        if line.startswith("+++ "):
            current_file = line[6:] if line.startswith("+++ b/") else line[4:]
            continue
        if not line.startswith("+"):
            continue
        body = line[1:]
        s = body.strip()
        if not s or s.startswith(("//", "*", "/*", "import ", "#include", "export *")) or s.startswith(("'", '"', "`")):
            continue
        for pat, rep in _MUTATIONS:
            for m in re.finditer(pat, body):
                if rep == "INC":
                    new = body[:m.start()] + str(int(m.group(1)) + 1) + body[m.end():]
                elif rep == "NEGRET":
                    expr = m.group(1).strip()
                    if expr in ("true", "false", "this", "*this") or len(expr) > 80:
                        continue
                    new = body[:m.start()] + f"return !({expr});" + body[m.end():]
                else:
                    new = body[:m.start()] + rep + body[m.end():]
                if new != body:
                    sites.append((i, "+" + new, f"{current_file}: `{s[:70]}` -> `{new.strip()[:70]}`"))
    rnd = random.Random(seed)
    rnd.shuffle(sites)
    chosen, used_lines = [], set()
    for i, new, desc in sites:
        if i in used_lines:
            continue
        used_lines.add(i)
        mutated = list(lines)
        mutated[i] = new
        chosen.append({"id": f"m{len(chosen) + 1}", "patch": "\n".join(mutated), "description": desc})
        if len(chosen) >= k:
            break
    return chosen


def mutation_and_flakiness(env: Env, p: Profile, work: Path, patch: str, test_code: str, f2p: Sequence[str],
                           k: int, seed: int) -> Dict[str, Any]:
    if work.exists():
        shutil.rmtree(work)
    stage_assets(work, p)
    _write(work / "solution.patch", patch if patch.endswith("\n") else patch + "\n")
    _write(work / p.feature_file, test_code)
    mutants = make_mutants(patch, k, seed)
    for m in mutants:
        _write(work / "mutants" / f"{m['id']}.patch", m["patch"] if m["patch"].endswith("\n") else m["patch"] + "\n")
    script = f"""cd /app
mkdir -p /work/rerun
git apply --whitespace=nowarn /work/solution.patch || exit 0
( {p.fmt(p.build_sh, '/work', '/work/rerun')} )
{p.fmt(p.feature_sh, '/work', '/work/rerun')}
git apply -R --whitespace=nowarn /work/solution.patch
for f in /work/mutants/*.patch; do
  [ -e "$f" ] || continue
  n=$(basename "$f" .patch); mkdir -p /work/m/$n
  if git apply --whitespace=nowarn "$f" 2>/dev/null; then
    if ( {p.fmt(p.build_sh, '/work', '/work/m/$n')} ); then
      {p.fmt(p.feature_sh, '/work', '/work/m/$n').replace(chr(10), chr(10) + '      ')}
    else echo build_failed > /work/m/$n/status; fi
    git apply -R --whitespace=nowarn "$f"
  else echo not_applied > /work/m/$n/status; fi
done
"""
    env.run(script, work, timeout=3600)
    rerun = load_outcomes(work / "rerun", ["feature.json"])
    flaky = [t for t in f2p if rerun.get(t) != "passed"]
    rows = []
    for m in mutants:
        mdir = work / "m" / m["id"]
        status = _tail(mdir / "status", 40).strip()
        res = load_outcomes(mdir, ["feature.json"])
        if status == "not_applied":
            continue
        killed = status == "build_failed" or any(res.get(t) != "passed" for t in f2p)
        rows.append({"id": m["id"], "mutation": m["description"], "killed": killed,
                     "how": "build/compile error" if status == "build_failed" else
                     ("feature test failed" if killed else "SURVIVED")})
    killed = sum(r["killed"] for r in rows)
    return {"flaky_tests": flaky, "rerun_ok": not flaky and bool(rerun), "mutants": rows,
            "mutation_score": round(killed / len(rows), 3) if rows else None}


# ============================================================================= 8. Harbor package
def _q(v: object) -> str:
    return json.dumps(str(v))


def harbor_test_sh(p: Profile) -> str:
    return f"""#!/bin/bash
# Verifier: build (if needed), run the new feature tests and the existing regression suite, compute the reward.
set -uo pipefail
mkdir -p /logs/verifier
echo 0 > /logs/verifier/reward.txt        # never trust a reward file written during the agent run
cd /app
( {p.fmt(p.build_sh, '/tests', '/logs/verifier')} ) || echo "build failed (see build.log)"
{p.fmt(p.suite_sh, '/tests', '/logs/verifier')}
cd /app
python3 /tests/poly_reward.py reward /tests/fail_to_pass.json /tests/pass_to_pass.json /logs/verifier/reward.txt \\
  {' '.join('/logs/verifier/' + o for o in p.suite_outputs)}
"""


SOLVE_SH = """#!/bin/bash
# Oracle: apply the reference implementation to the unmodified repository.
set -euo pipefail
cd /app
git apply --whitespace=nowarn /solution/solution.patch
echo "reference solution applied"
"""


def harbor_task_toml(task_id: str, p: Profile, commit: str, meta: Dict[str, Any], org: str) -> str:
    targets = ", ".join(_q(f) for f in meta["target_files"])
    return f"""schema_version = "1.4"
base_commit = {_q(commit)}
source = {_q(p.url)}
artifacts = []

[task]
name = {_q(f"{org}/{task_id}")}
version = "1.0.0"
description = {_q(meta['title'])}
keywords = [{_q(p.key)}, {_q(meta['category'])}, "feature-development", {_q(p.language.lower())}]

[metadata]
repository = {_q(p.owner_name)}
repository_url = {_q(p.url)}
base_commit = {_q(commit)}
release_tag = {_q(p.ref)}
license = {_q(p.license)}
language = {_q(p.language)}
test_runner = {_q(p.test_runner)}
task_type = "feature-development"
category = {_q(meta['category'])}
difficulty = {_q(meta['difficulty'])}
target_files = [{targets}]
fail_to_pass_count = {meta['fail_to_pass_count']}
pass_to_pass_count = {meta['pass_to_pass_count']}
mutation_score = {meta['mutation_score'] if meta.get('mutation_score') is not None else -1}
generator = "coding-task-factory"
generator_provider = {_q(meta['provider'])}
generator_model = {_q(meta['model'])}

[verifier]
timeout_sec = 1800.0
environment_mode = "shared"

[agent]
timeout_sec = 3600.0

[environment]
network_mode = "public"
build_timeout_sec = 1800.0
os = "linux"
cpus = {p.cpus}
memory_mb = {p.memory_mb}
workdir = "/app"
"""


def difficulty(patch: str, n_f2p: int) -> str:
    changed = sum(1 for l in patch.splitlines() if l[:1] in "+-" and not l.startswith(("+++", "---")))
    files = len(re.findall(r"^diff --git", patch, re.M))
    score = changed / 40 + (files - 1) * 0.8 + n_f2p / 10
    return "easy" if score < 1.5 else ("medium" if score < 3.5 else "hard")


def write_package(pkg: Path, p: Profile, env: Env, task: Dict[str, Any], org: str) -> Path:
    if pkg.exists():
        shutil.rmtree(pkg)
    _write(pkg / "instruction.md", task["instruction_md"].rstrip() + "\n")
    _write(pkg / "task.toml", harbor_task_toml(pkg.name, p, env.commit, task["meta"], org))
    _write(pkg / "environment" / "Dockerfile", env.dockerfile)
    _write(pkg / "solution" / "solve.sh", SOLVE_SH)
    _write(pkg / "solution" / "solution.patch", task["patch"] if task["patch"].endswith("\n") else task["patch"] + "\n")
    _write(pkg / "tests" / "test.sh", harbor_test_sh(p))
    _write(pkg / "tests" / p.feature_file, task["test_code"])
    _write(pkg / "tests" / "fail_to_pass.json", json.dumps(task["f2p"], indent=2) + "\n")
    _write(pkg / "tests" / "pass_to_pass.json", json.dumps(task["p2p"], indent=2) + "\n")
    shutil.copy2(ASSETS / "poly_reward.py", pkg / "tests" / "poly_reward.py")
    for a in p.extra_assets:
        shutil.copy2(ASSETS / a, pkg / "tests" / a)
    return pkg


# ============================================================================= orchestration
@dataclass
class FactoryConfig:
    n_tasks: int = 5
    n_ideas: int = 9
    max_repairs: int = 2
    workers: int = 3
    mutants: int = 6
    seed: int = 42
    harbor_validate: bool = True
    org: str = "coding-task-factory"
    resume: bool = True


class Factory:
    def __init__(self, p: Profile, llm: "FallbackLLM | LLMClient", cfg: FactoryConfig, out_root: Path,
                 echo: Echo = print) -> None:
        llm = llm if isinstance(llm, FallbackLLM) else FallbackLLM([llm])
        self.p, self.llm, self.cfg, self.echo = p, llm, cfg, echo
        self.out = Path(out_root) / p.key
        self.lock = threading.Lock()
        self.log: List[Dict[str, Any]] = []

    def _event(self, **kw: Any) -> None:
        kw["t"] = round(time.time(), 1)
        with self.lock:
            self.log.append(kw)
            with (self.out / "logs" / "factory.jsonl").open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(kw) + "\n")

    # ---------------------------------------------------------------- one idea -> one task (or None)
    def _load_previous(self) -> None:
        """Resume support: reuse tasks accepted by an earlier run, skip ideas it already discarded."""
        self.prev_accepted: Dict[str, Dict[str, Any]] = {}
        self.prev_discarded: set = set()
        if not self.cfg.resume:
            return
        log = self.out / "logs" / "factory.jsonl"
        if log.exists():
            for line in log.read_text(encoding="utf-8").splitlines():
                try:
                    e = json.loads(line)
                except ValueError:
                    continue
                if e.get("ok") is False and (e.get("attempt") == self.cfg.max_repairs
                                             or e.get("stage") in ("llm", "novelty", "flaky", "resumed-discard")):
                    self.prev_discarded.add(e.get("task"))
        for meta_f in sorted((self.out / "tasks").glob("*/metadata.json")):
            tdir, pkg = meta_f.parent, self.out / "harbor_tasks" / meta_f.parent.name / "tests"
            try:
                meta = json.loads(meta_f.read_text(encoding="utf-8"))
                self.prev_accepted[meta["task_id"]] = {
                    "task_id": meta["task_id"], "meta": meta,
                    "instruction_md": (tdir / "instruction.md").read_text(encoding="utf-8"),
                    "patch": (tdir / "solution.patch").read_text(encoding="utf-8"),
                    "test_code": (tdir / self.p.feature_file).read_text(encoding="utf-8"),
                    "f2p": _read_json(pkg / "fail_to_pass.json", []), "p2p": _read_json(pkg / "pass_to_pass.json", [])}
            except (OSError, ValueError, KeyError):
                continue
        self.prev_discarded -= set(self.prev_accepted)

    def build_task(self, idea: Dict[str, Any], env: Env, repo: Path, stable: Sequence[str],
                   upstream: Optional[Path]) -> Optional[Dict[str, Any]]:
        p, task_id = self.p, f"{self.p.key}-{idea['slug']}"
        if task_id in self.prev_discarded or task_id in self.prev_accepted:
            self.echo(f"  [{task_id}] skipped: already handled in the previous run")
            return None
        system, user = implement_prompt(repo, p, idea)
        bundle: Dict[str, Any] = {}
        history: List[Dict[str, Any]] = []
        for attempt in range(self.cfg.max_repairs + 1):
            try:
                if attempt == 0:
                    bundle = self.llm.complete_json("implement", system, user, {"task": task_id})
                else:
                    bundle = self.llm.complete_json("repair", system, user + "\n\n" + repair_prompt(bundle, problem, logs),
                                                    {"task": task_id, "attempt": attempt})
                for key in ("instruction_md", "solution_edits", "test_code"):
                    if not bundle.get(key):
                        raise LLMOutputError(f"missing '{key}' in the reply")
                patch = make_patch(repo, p, bundle)
            except (LLMOutputError, ValueError, TypeError) as exc:
                problem, logs = f"the reply could not be turned into a patch: {exc}", ""
                history.append({"attempt": attempt, "stage": "patch", "problem": problem})
                self._event(task=task_id, attempt=attempt, stage="patch", ok=False, problem=problem[:300])
                self.echo(f"  [{task_id}] attempt {attempt + 1}: {problem[:160]}")
                continue
            except Exception as exc:  # provider errors: stop this idea
                self._event(task=task_id, attempt=attempt, stage="llm", ok=False, problem=str(exc)[:300])
                self.echo(f"  [{task_id}] LLM error: {str(exc)[:200]}")
                return None
            author = model_of(self.llm.last)
            v = validate(env, p, self.out / "work" / task_id / f"attempt{attempt}", patch, bundle["test_code"], stable)
            history.append({"attempt": attempt, "stage": v.stage, "ok": v.ok, "problem": v.problem,
                            "f2p": len(v.f2p), "seconds": round(v.seconds)})
            self._event(task=task_id, attempt=attempt, stage=v.stage, ok=v.ok, problem=v.problem[:300], f2p=len(v.f2p))
            if not v.ok:
                problem, logs = v.problem, v.logs
                self.echo(f"  [{task_id}] attempt {attempt + 1} rejected ({v.seconds:.0f}s): {problem[:180]}")
                continue
            nov = novelty(patch, repo, upstream, p)
            if nov["found_upstream"]:
                self.echo(f"  [{task_id}] rejected: feature appears to exist upstream ({nov['found_upstream'][:4]})")
                self._event(task=task_id, stage="novelty", ok=False, found=nov["found_upstream"])
                return None
            self.echo(f"  [{task_id}] VALID on attempt {attempt + 1}: {len(v.f2p)} fail-to-pass, {len(v.p2p)} pass-to-pass "
                      f"({v.seconds:.0f}s); mutation testing ...")
            mut = mutation_and_flakiness(env, p, self.out / "work" / task_id / "mutation", patch, bundle["test_code"],
                                         v.f2p, self.cfg.mutants, self.cfg.seed)
            if not mut["rerun_ok"]:
                self.echo(f"  [{task_id}] rejected: feature tests are flaky on re-run ({mut['flaky_tests'][:3]})")
                self._event(task=task_id, stage="flaky", ok=False)
                return None
            self.echo(f"  [{task_id}] mutation score {mut['mutation_score']} "
                      f"({sum(m['killed'] for m in mut['mutants'])}/{len(mut['mutants'])} mutants killed)")
            meta = {
                "task_id": task_id, "title": bundle.get("title") or idea["title"], "category": idea["category"],
                "idea": idea, "repository": p.owner_name, "base_commit": env.commit, "release_tag": p.ref,
                "language": p.language, "test_runner": p.test_runner,
                "target_files": sorted({re.sub(r"^b/", "", m) for m in re.findall(r"^\+\+\+ (\S+)", patch, re.M)}),
                "difficulty": difficulty(patch, len(v.f2p)), "attempts": attempt + 1, "repaired": attempt > 0,
                "history": history, "fail_to_pass_count": len(v.f2p), "pass_to_pass_count": len(v.p2p),
                "mutation_score": mut["mutation_score"], "mutation": mut, "novelty": nov,
                "provider": author[0], "model": author[1],
            }
            return {"task_id": task_id, "instruction_md": bundle["instruction_md"], "patch": patch,
                    "test_code": bundle["test_code"], "f2p": v.f2p, "p2p": v.p2p, "meta": meta}
        self.echo(f"  [{task_id}] discarded after {self.cfg.max_repairs + 1} attempts")
        return None

    # ---------------------------------------------------------------- whole run
    def run(self) -> Dict[str, Any]:
        t0 = time.time()
        p, cfg = self.p, self.cfg
        for sub in ("tasks", "harbor_tasks", "harbor_jobs", "results", "logs", "work"):
            (self.out / sub).mkdir(parents=True, exist_ok=True)
        self._load_previous()
        if self.prev_accepted or self.prev_discarded:
            self.echo(f"  resume: {len(self.prev_accepted)} accepted task(s) reused, "
                      f"{len(self.prev_discarded)} discarded idea(s) skipped")
        (self.out / "logs" / "factory.jsonl").write_text("", encoding="utf-8")
        for tid in sorted(self.prev_discarded):                        # keep the record for the next resume
            self._event(task=tid, stage="resumed-discard", ok=False)
        self.echo(f"== {p.owner_name} ({p.language}, {p.test_runner}) ==")
        repo, commit = resolve_repo(p, self.echo)
        self.echo(f"  base commit {commit} (tag {p.ref})")
        env = Env(p, commit, self.out / "work", self.echo)
        env.build()
        base = baseline(env, self.out / "work", self.echo)
        stable = base["stable_pass"]
        upstream = upstream_checkout(p, self.echo)

        self.echo(f"  ideation with {self.llm.name} ...")
        ideas = ideate(self.llm, repo, p, commit, cfg.n_ideas, self.echo)
        _write(self.out / "results" / "ideas.json", json.dumps(ideas, indent=2))
        self.echo(f"  {len(ideas)} distinct ideas: " + "; ".join(f"{i['slug']} [{i['category']}]" for i in ideas))

        accepted: List[Dict[str, Any]] = []
        cat_count: Dict[str, int] = {}
        for tid in sorted(self.prev_accepted)[:cfg.n_tasks]:          # resume: earlier accepted tasks count first
            task = self.prev_accepted[tid]
            accepted.append(task)
            cat_count[task["meta"]["category"]] = cat_count.get(task["meta"]["category"], 0) + 1
            self.echo(f"  [{tid}] reused from the previous run (already validated)")
        queue = [i for i in ideas if f"{p.key}-{i['slug']}" not in self.prev_accepted]
        rounds = 0
        with cf.ThreadPoolExecutor(max_workers=cfg.workers) as pool:
            running: Dict[cf.Future, Dict[str, Any]] = {}

            def submit_next() -> None:
                while queue and len(accepted) + len(running) < cfg.n_tasks + 1:
                    idea = queue.pop(0)
                    running[pool.submit(self.build_task, idea, env, repo, stable, upstream)] = idea

            submit_next()
            while running:
                done, _ = cf.wait(list(running), return_when=cf.FIRST_COMPLETED)
                for fut in done:
                    running.pop(fut)
                    try:
                        task = fut.result()
                    except Exception as exc:  # keep the factory going
                        self.echo(f"  [error] {exc}")
                        task = None
                    if task and len(accepted) < cfg.n_tasks:
                        cat = task["meta"]["category"]
                        if cat_count.get(cat, 0) >= 2:
                            self.echo(f"  [{task['task_id']}] skipped: category '{cat}' already used twice")
                        else:
                            cat_count[cat] = cat_count.get(cat, 0) + 1
                            accepted.append(task)
                            self._save(task, env)
                if len(accepted) >= cfg.n_tasks:
                    queue.clear()
                submit_next()
                if not running and len(accepted) < cfg.n_tasks and not queue:
                    rounds += 1
                    if rounds > 3:
                        self.echo("  [warn] 3 extra ideation rounds used; finishing with what is accepted")
                        break
                    self.echo(f"  {len(accepted)}/{cfg.n_tasks} tasks so far; asking for more ideas (round {rounds}) ...")
                    try:
                        more = ideate(self.llm, repo, p, commit, cfg.n_ideas, self.echo, avoid=ideas)
                    except (LLMError, FactoryError) as exc:
                        self.echo(f"  [warn] no further ideas ({str(exc)[:200]}); finishing with what is accepted")
                        more = []
                    seen = [t["meta"]["idea"] for t in accepted] + ideas
                    queue = [i for i in more if not any(_similar(i, s) for s in seen)]
                    ideas += queue
                    if not queue:
                        break
                    submit_next()

        harbor_rows: List[Dict[str, Any]] = []
        if cfg.harbor_validate and accepted:
            harbor_rows = self.harbor_validate([self.out / "harbor_tasks" / t["task_id"] for t in accepted])
        summary = self._summary(accepted, ideas, base, harbor_rows, time.time() - t0)
        self.echo(f"  done: {len(accepted)} tasks in {summary['wall_clock_sec'] / 60:.1f} min; LLM {summary['llm']}")
        return summary

    def _save(self, task: Dict[str, Any], env: Env) -> None:
        tdir = self.out / "tasks" / task["task_id"]
        if tdir.exists():
            shutil.rmtree(tdir)
        _write(tdir / "instruction.md", task["instruction_md"].rstrip() + "\n")
        _write(tdir / "solution.patch", task["patch"])
        _write(tdir / self.p.feature_file, task["test_code"])
        _write(tdir / "metadata.json", json.dumps(task["meta"], indent=2))
        write_package(self.out / "harbor_tasks" / task["task_id"], self.p, env, task, self.cfg.org)
        self.echo(f"  [saved] {task['task_id']} -> {self.out / 'harbor_tasks' / task['task_id']}")

    def harbor_validate(self, packages: List[Path]) -> List[Dict[str, Any]]:
        from src.harbor_export import find_harbor_cli, validate_packages

        cli = find_harbor_cli(None, "auto", "ctf-harbor-runner:0.25.0", self.echo)
        if not cli:
            self.echo("  [warn] Harbor CLI unavailable: nop/oracle validation skipped")
            return []
        self.echo(f"  Harbor validation matrix (nop -> 0.0, oracle -> 1.0) via {cli} ...")
        rows = validate_packages(packages, self.out / "harbor_jobs", cli, self.echo)
        _write(self.out / "results" / "harbor_validation.json", json.dumps(rows, indent=2))
        return rows

    def _summary(self, accepted, ideas, base, harbor_rows, wall) -> Dict[str, Any]:
        attempts = [e for e in self.log if "attempt" in e]
        summary = {
            "repository": self.p.owner_name, "language": self.p.language, "test_runner": self.p.test_runner,
            "release_tag": self.p.ref, "base_commit": base["commit"],
            "baseline": {"total": base["total"], "stable_pass": len(base["stable_pass"]), "flaky": len(base["flaky"]),
                         "failing": len(base["failing"])},
            "ideas": len(ideas), "attempts": len(attempts),
            "rejections_by_stage": _count(e.get("stage") for e in self.log if e.get("ok") is False),
            "tasks": [{k: t["meta"][k] for k in ("task_id", "title", "category", "difficulty", "attempts",
                                               "fail_to_pass_count", "pass_to_pass_count", "mutation_score")}
                      for t in accepted],
            "harbor": harbor_rows,
            "llm": self.llm.stats,
            "wall_clock_sec": round(wall),
        }
        _write(self.out / "results" / "factory_summary.json", json.dumps(summary, indent=2))
        return summary


def _count(items) -> Dict[str, int]:
    out: Dict[str, int] = {}
    for i in items:
        out[str(i)] = out.get(str(i), 0) + 1
    return out
