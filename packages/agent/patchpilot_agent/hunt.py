"""Bug hunting: find likely defects in a repository nobody filed an issue for.

A hunt has two halves, and only the second one is trusted:

1. **Discovery.** Rank the repository's Python files by how likely they are to
   hide a bug (control-flow density, size, no test touching them, recent
   churn), show the top ones to the model with line numbers, and ask for
   concrete defects with evidence. Every claim is checked against the code: a
   finding whose file, line or symbol does not exist is dropped.
2. **Verification.** Each surviving finding becomes the issue of an ordinary
   repair run with ``require_regression_test`` set, so it is reported fixed only
   if a new test fails on the original code and passes with the fix. A model
   that "finds" a bug that is not there cannot write such a test, and the run
   ends unfixed instead of shipping a plausible-looking non-fix.

Discovery output is a list of *suspicions*. Only verified runs are findings.
"""

from __future__ import annotations

import ast
import json
import re
import subprocess
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from patchpilot_core.config import Settings
from patchpilot_core.errors import ModelAdapterError, StructuredOutputError
from patchpilot_core.interfaces import LLMAdapter
from patchpilot_core.logging import get_logger
from patchpilot_core.models import ChatMessage, IssueSpec, RepositorySpec, TokenUsage

from .structured import extract_json_object

logger = get_logger(__name__, component="hunt")

HUNT_LABEL = "patchpilot-hunt"
DEFAULT_MAX_FINDINGS = 3
DEFAULT_BATCH_CHARS = 20_000
DEFAULT_MAX_BATCHES = 2
MAX_FILE_BYTES = 120_000

_SKIP_DIRS = {
    ".git", ".hg", ".svn", ".venv", "venv", "env", ".tox", ".nox", "node_modules",
    "__pycache__", "build", "dist", "site-packages", "migrations", "docs", ".eggs",
}  # fmt: skip
_SKIP_NAMES = {"setup.py", "conftest.py", "noxfile.py", "manage.py", "__main__.py"}

HUNT_SYSTEM = """\
You are a meticulous senior engineer reviewing code for real defects.

Report only defects where the code demonstrably contradicts its own name,
docstring, comments, type hints, or how its callers use it. Typical examples:
a wrong operator, an off-by-one, an inverted condition, a wrong return value, an
edge case that crashes (division by zero, empty input, None), wrong argument
order or count, a mutable default argument shared between calls, a bad
recursion base case.

A comment that describes a problem (e.g. "# Bug: ...", FIXME, "this breaks
when ...") is strong evidence: verify it against the code and report it.

Work function by function: for each one, compare what the code does with what
its name, docstring and comments say it should do, and try one ordinary input
and one edge case (empty, zero, None, mixed case, boundary) in your head. Only
then decide. Do not answer "no findings" without having done this.

Do NOT report style, naming, missing documentation, performance, missing
validation of inputs the code never promises to handle, or anything you cannot
point at. Every finding must be provable by a small unit test.

Reply with a single JSON object and nothing else:
{"findings": [{"path": "repo/relative/path.py", "line": <line number>,
  "symbol": "<function or Class.method>", "title": "<one line>",
  "description": "<what is wrong and why>",
  "expected": "<concrete input and the correct output or behaviour>",
  "evidence": "<the line(s) that are wrong, and what shows intent>",
  "confidence": <0..1>}]}
Most certain first. If there is no real defect, reply {"findings": []}.
"""


@dataclass(slots=True)
class RankedFile:
    path: str
    score: float
    reasons: list[str] = field(default_factory=list)


@dataclass(slots=True)
class Finding:
    """A suspected defect, checked against the code but not yet verified."""

    path: str
    line: int
    symbol: str
    title: str
    description: str
    expected: str
    evidence: str
    confidence: float

    def to_issue(self) -> IssueSpec:
        body = (
            f"**Suspected defect found by RepoMind's bug hunt** (unverified until a "
            f"regression test proves it).\n\n"
            f"Location: `{self.path}` line {self.line}, in `{self.symbol}`\n\n"
            f"What is wrong: {self.description}\n\n"
            f"Expected behaviour: {self.expected}\n\n"
            f"Evidence: {self.evidence}\n"
        )
        return IssueSpec(source="manual", title=self.title[:200], body=body, labels=[HUNT_LABEL])

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class FindingGroup:
    """Suspected defects in one file, verified together in one repair run.

    One run per file rather than per finding: the model sees every suspicion
    about the code it is editing, the patches cannot conflict, and a hunt costs
    a fraction of the tokens -- which matters on a free-tier daily quota.
    """

    path: str
    findings: list[Finding]

    def to_issue(self) -> IssueSpec:
        if len(self.findings) == 1:
            return self.findings[0].to_issue()
        items = "\n".join(
            f"{index}. **{finding.title}** (`{finding.symbol}`, line {finding.line})\n"
            f"   - What is wrong: {finding.description}\n"
            f"   - Expected: {finding.expected}\n"
            f"   - Evidence: {finding.evidence}"
            for index, finding in enumerate(self.findings, 1)
        )
        body = (
            f"**{len(self.findings)} suspected defects in `{self.path}`, found by "
            f"RepoMind's bug hunt** (unverified until regression tests prove them).\n\n"
            f"{items}\n\nFix every one that is real, with a test for each. If one turns "
            f"out not to be a bug, leave that code alone and say so in the plan."
        )
        title = f"{len(self.findings)} suspected defects in {self.path}"
        return IssueSpec(source="manual", title=title[:200], body=body, labels=[HUNT_LABEL])

    def as_dict(self) -> dict[str, Any]:
        return {"path": self.path, "findings": [f.as_dict() for f in self.findings]}


def group_findings(findings: list[Finding]) -> list[FindingGroup]:
    """Group findings by file, most confident file first."""
    groups: dict[str, FindingGroup] = {}
    for finding in findings:
        groups.setdefault(finding.path, FindingGroup(finding.path, [])).findings.append(finding)
    return sorted(groups.values(), key=lambda g: -max(f.confidence for f in g.findings))


def is_quota_exhausted(error: str | None) -> bool:
    """The model cannot serve any more requests like these (today, or at all)."""
    text = (error or "").lower()
    markers = ("per day", "(tpd)", "(rpd)", "daily", "request too large")
    return "429" in text and any(marker in text for marker in markers)


@dataclass(slots=True)
class HuntReport:
    files_ranked: list[RankedFile]
    files_scanned: list[str]
    findings: list[Finding]
    rejected: list[str]
    usage: TokenUsage
    batches: int
    answered_by: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "files_ranked": [asdict(item) for item in self.files_ranked[:20]],
            "files_scanned": self.files_scanned,
            "findings": [finding.as_dict() for finding in self.findings],
            "rejected": self.rejected,
            "input_tokens": self.usage.input_tokens,
            "output_tokens": self.usage.output_tokens,
            "batches": self.batches,
            "answered_by": self.answered_by,
        }


# --------------------------------------------------------------------- ranking


def _is_test_path(relative: str) -> bool:
    parts = relative.split("/")
    name = parts[-1]
    return (
        any(part in ("tests", "test", "testing") for part in parts[:-1])
        or name.startswith("test_")
        or name.endswith("_test.py")
    )


def _python_files(root: Path) -> list[Path]:
    found: list[Path] = []
    stack = [root]
    while stack:
        directory = stack.pop()
        try:
            entries = sorted(directory.iterdir())
        except OSError:
            continue
        for entry in entries:
            if entry.is_symlink():
                continue
            if entry.is_dir():
                if entry.name not in _SKIP_DIRS and not entry.name.startswith("."):
                    stack.append(entry)
            elif entry.suffix == ".py":
                found.append(entry)
    return found


def _recent_churn(root: Path) -> dict[str, int]:
    """How often each file changed in the last 100 commits (empty without git)."""
    if not (root / ".git").exists():
        return {}
    try:
        log = subprocess.run(
            ["git", "log", "-n", "100", "--name-only", "--pretty=format:"],
            cwd=root,
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return {}
    counts: dict[str, int] = {}
    for line in log.stdout.splitlines():
        line = line.strip()
        if line.endswith(".py"):
            counts[line] = counts.get(line, 0) + 1
    return counts


_BUG_MARKER_RE = re.compile(r"#.*\b(?:bug|fixme|todo|hack|xxx|broken|wrong)\b", re.IGNORECASE)

_BRANCHY = (
    ast.If, ast.For, ast.While, ast.Try, ast.BoolOp, ast.Compare, ast.IfExp,
    ast.comprehension, ast.Subscript, ast.BinOp,
)  # fmt: skip


def rank_files(root: Path) -> list[RankedFile]:
    """Order source files by how likely they are to hide a reviewable bug."""
    sources: dict[str, str] = {}
    test_text = []
    for file in _python_files(root):
        relative = file.relative_to(root).as_posix()
        try:
            if file.stat().st_size > MAX_FILE_BYTES:
                continue
            text = file.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        if _is_test_path(relative):
            test_text.append(text)
        elif file.name not in _SKIP_NAMES:
            sources[relative] = text
    tests_blob = "\n".join(test_text)
    churn = _recent_churn(root)

    ranked: list[RankedFile] = []
    for relative, text in sources.items():
        try:
            tree = ast.parse(text)
        except (SyntaxError, ValueError):
            continue
        functions = sum(
            isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) for node in ast.walk(tree)
        )
        if functions == 0:
            continue  # constants, re-exports: nothing a unit test could pin down
        branchy = sum(isinstance(node, _BRANCHY) for node in ast.walk(tree))
        lines = max(1, len(text.splitlines()))
        score = branchy / 10 + functions / 2 + min(lines, 600) / 200
        reasons = [f"{functions} functions", f"{branchy} branches/operations"]
        markers = len(_BUG_MARKER_RE.findall(text))
        if markers:
            # Authors flag known problems; a reviewer should start there.
            score += min(markers, 10) * 1.5
            reasons.append(f"{markers} bug/TODO marker comment(s)")
        module = Path(relative).stem
        if module not in tests_blob:
            score *= 1.5
            reasons.append("no test mentions it")
        if churn.get(relative):
            score += min(churn[relative], 10) / 2
            reasons.append(f"changed in {churn[relative]} recent commits")
        ranked.append(RankedFile(relative, round(score, 2), reasons))
    ranked.sort(key=lambda item: (-item.score, item.path))
    return ranked


# ------------------------------------------------------------------- discovery


def _numbered(text: str) -> str:
    return "\n".join(f"{number:>4}| {line}" for number, line in enumerate(text.splitlines(), 1))


def _batches(root: Path, ranked: list[RankedFile], budget: int, limit: int) -> list[list[str]]:
    batches: list[list[str]] = []
    current: list[str] = []
    used = 0
    for item in ranked:
        size = (root / item.path).stat().st_size
        if size > budget:
            continue
        if used + size > budget and current:
            batches.append(current)
            if len(batches) >= limit:
                return batches
            current, used = [], 0
        current.append(item.path)
        used += size
    if current and len(batches) < limit:
        batches.append(current)
    return batches


def _symbols(text: str) -> dict[str, tuple[int, int]]:
    """Function and method names with their line spans."""
    spans: dict[str, tuple[int, int]] = {}
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):
        return spans
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef):
            for child in node.body:
                if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef):
                    span = (child.lineno, child.end_lineno or child.lineno)
                    spans[f"{node.name}.{child.name}"] = span
                    spans.setdefault(child.name, span)
        elif isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            spans.setdefault(node.name, (node.lineno, node.end_lineno or node.lineno))
    return spans


def _check(raw: dict[str, Any], root: Path, shown: set[str]) -> Finding | str:
    """Turn one model claim into a Finding, or say why it is rejected."""
    path = str(raw.get("path", "")).strip().lstrip("./")
    if path not in shown:
        return f"{path or '<no path>'}: not one of the files reviewed"
    text = (root / path).read_text(encoding="utf-8")
    lines = text.splitlines()
    try:
        line = int(raw.get("line", 0))
    except (TypeError, ValueError):
        line = 0
    symbol = re.sub(r"\(.*$", "", str(raw.get("symbol", "")).strip())
    spans = _symbols(text)
    span = spans.get(symbol) or spans.get(symbol.split(".")[-1])
    if span is None:
        # The model named no known symbol; fall back to the one enclosing the line.
        enclosing = [(name, s) for name, s in spans.items() if s[0] <= line <= s[1]]
        if not enclosing:
            return f"{path}:{line}: no function there"
        symbol, span = min(enclosing, key=lambda item: item[1][1] - item[1][0])
    if not 1 <= line <= len(lines) or not span[0] <= line <= span[1]:
        line = span[0]
    title = str(raw.get("title", "")).strip()
    description = str(raw.get("description", "")).strip()
    if len(title) < 5 or len(description) < 10:
        return f"{path}:{line}: too vague to verify"
    try:
        confidence = max(0.0, min(1.0, float(raw.get("confidence", 0.5))))
    except (TypeError, ValueError):
        confidence = 0.5
    return Finding(
        path=path,
        line=line,
        symbol=symbol,
        title=title,
        description=description,
        expected=str(raw.get("expected", "")).strip(),
        evidence=str(raw.get("evidence", "")).strip(),
        confidence=round(confidence, 2),
    )


def discover(
    root: Path,
    adapter: LLMAdapter,
    *,
    focus: str | None = None,
    max_findings: int = DEFAULT_MAX_FINDINGS,
    batch_chars: int = DEFAULT_BATCH_CHARS,
    max_batches: int = DEFAULT_MAX_BATCHES,
) -> HuntReport:
    """Ask the model for suspected defects in the highest-ranked files."""
    ranked = rank_files(root)
    batches = _batches(root, ranked, batch_chars, max_batches)
    usage = TokenUsage()
    findings: list[Finding] = []
    rejected: list[str] = []
    scanned: list[str] = []
    answered_by: list[str] = []

    for batch in batches:
        scanned.extend(batch)
        files = "\n\n".join(
            f"### {path}\n```python\n{_numbered((root / path).read_text(encoding='utf-8'))}\n```"
            for path in batch
        )
        request = (
            f"Review these files (line numbers on the left) and report up to "
            f"{max_findings} real defects.\n\n"
            + (f"## What the user asked you to look for\n{focus.strip()}\n\n" if focus else "")
            + files
        )
        messages = [
            ChatMessage(role="system", content=HUNT_SYSTEM),
            ChatMessage(role="user", content=request),
        ]
        payload: dict[str, Any] | None = None
        failure = ""
        for attempt in range(2):
            try:
                response = adapter.complete(messages, temperature=0.0)
            except ModelAdapterError as exc:
                if not findings and not payload:
                    raise
                failure = f"a later batch failed: {exc.message}"
                break
            usage = usage + response.usage
            model = (response.raw or {}).get("answered_by")
            if model and model not in answered_by:
                answered_by.append(str(model))
            try:
                payload = extract_json_object(response.text)
                break
            except (StructuredOutputError, ValueError, json.JSONDecodeError):
                cut = response.finish_reason == "length"
                failure = (
                    f"the reply for a batch ({model or 'model'}) was "
                    + ("cut off before its JSON" if cut else "not JSON")
                    + (" twice" if attempt else "")
                )
                # Some models think out loud and run out of room; ask once more,
                # firmly, and let a router pick a model again.
                messages = [
                    *messages[:2],
                    ChatMessage(
                        role="user",
                        content=(
                            "Your previous reply was not the required JSON object"
                            + (" (it ran out of space while reasoning)" if cut else "")
                            + ". Do not explain or reason in the reply. Respond with ONLY "
                            '{"findings": [...]} now.'
                        ),
                    ),
                ]
        if payload is None:
            rejected.append(failure or "the model's reply for a batch was not JSON")
            if failure.startswith("a later batch failed"):
                break
            continue
        claims = payload.get("findings") if isinstance(payload, dict) else None
        for raw in claims if isinstance(claims, list) else []:
            if not isinstance(raw, dict):
                continue
            checked = _check(raw, root, set(batch))
            if isinstance(checked, Finding):
                findings.append(checked)
            else:
                rejected.append(checked)

    unique: dict[tuple[str, str], Finding] = {}
    for finding in findings:
        key = (finding.path, finding.symbol)
        if key not in unique or unique[key].confidence < finding.confidence:
            unique[key] = finding
    ordered = sorted(unique.values(), key=lambda f: (-f.confidence, f.path, f.line))
    logger.info(
        "bug hunt discovery finished",
        extra={"scanned": len(scanned), "findings": len(ordered), "rejected": len(rejected)},
    )
    return HuntReport(
        files_ranked=ranked,
        files_scanned=scanned,
        findings=ordered[:max_findings],
        rejected=rejected,
        usage=usage,
        batches=len(batches),
        answered_by=answered_by,
    )


def hunt_repository(
    repository: RepositorySpec,
    *,
    model: str,
    settings: Settings,
    focus: str | None = None,
    max_findings: int = DEFAULT_MAX_FINDINGS,
) -> tuple[RepositorySpec, HuntReport]:
    """Clone (or reuse) the repository and run discovery on its pinned checkout.

    Returns the pinned repository spec, so every verification run created from
    the report repairs exactly the code that was reviewed.
    """
    from .adapters.factory import build_adapter
    from .ingest import ingest_repository

    ingested = ingest_repository(repository, settings)
    adapter = build_adapter(model, settings)
    report = discover(
        ingested.path,
        adapter,
        focus=focus,
        max_findings=max_findings,
        batch_chars=settings.hunt_batch_chars,
        max_batches=settings.hunt_max_batches,
    )
    return ingested.spec, report
