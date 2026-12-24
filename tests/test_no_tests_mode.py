"""No-tests mode: a repository without tests is fixed together with new tests.

The guard that matters: the model's tests must fail on the original code. A
model that writes tests which pass either way would otherwise grade itself.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from patchpilot_agent import run_agent
from patchpilot_agent import runner as runner_module
from patchpilot_agent.graph import collected_no_tests
from patchpilot_core.enums import CommandKind, RunStatus, SandboxStatus
from patchpilot_core.models import (
    ChatMessage,
    CommandResult,
    IssueSpec,
    LLMResponse,
    RepositorySpec,
    RunConfig,
    SandboxLimits,
    TokenUsage,
)

SOURCE = "def add_numbers(a, b):\n    return a * b\n"
FIX = (
    "--- a/Python/bug.py\n+++ b/Python/bug.py\n@@ -1,2 +1,2 @@\n"
    " def add_numbers(a, b):\n-    return a * b\n+    return a + b\n"
)
LOAD = (
    "+import importlib.util\n+import pathlib\n+\n"
    "+_PATH = pathlib.Path(__file__).parents[1] / 'Python' / 'bug.py'\n"
    "+_SPEC = importlib.util.spec_from_file_location('bug', _PATH)\n"
    "+bug = importlib.util.module_from_spec(_SPEC)\n"
    "+_SPEC.loader.exec_module(bug)\n+\n"
)
GOOD_TEST = (
    "--- /dev/null\n+++ b/tests/test_patchpilot_regression.py\n@@ -0,0 +1,11 @@\n"
    + LOAD
    + "+def test_add_numbers_adds():\n+    assert bug.add_numbers(2, 3) == 5\n"
)
TRIVIAL_TEST = (
    "--- /dev/null\n+++ b/tests/test_patchpilot_regression.py\n@@ -0,0 +1,11 @@\n"
    + LOAD
    + "+def test_add_numbers_exists():\n+    assert callable(bug.add_numbers)\n"
)
PLAN = json.dumps(
    {
        "root_cause": "add_numbers multiplies instead of adding.",
        "files_to_change": ["Python/bug.py", "tests/test_patchpilot_regression.py"],
        "tests_to_run": [],
        "patch_strategy": "Use + and add a regression test for add_numbers.",
        "confidence": 0.9,
    }
)


class Scripted:
    """Answers PLAN with a fixed plan and each GENERATE_PATCH with the next diff."""

    def __init__(self, diffs: list[str]) -> None:
        self.diffs = list(diffs)
        self.name = "scripted"
        self.model = "scripted"
        self.prompts: list[str] = []

    def complete(self, messages: list[ChatMessage], **_: object) -> LLMResponse:
        prompt = messages[-1].content
        self.prompts.append(prompt)
        text = PLAN if "RepoMind-Task: PLAN" in prompt else self.diffs.pop(0)
        return LLMResponse(text=text, model="scripted", usage=TokenUsage(), latency_ms=1)


@pytest.fixture
def testless_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "BugFix"
    (repo / "Python").mkdir(parents=True)
    (repo / "Python" / "bug.py").write_text(SOURCE, encoding="utf-8")
    return repo


def _run(repo: Path, settings, monkeypatch, diffs: list[str], attempts: int):
    adapter = Scripted(diffs)
    monkeypatch.setattr(runner_module, "build_adapter", lambda model, settings=None: adapter)
    outcome = run_agent(
        repository=RepositorySpec(url=str(repo)),
        issue=IssueSpec(source="manual", title="add_numbers multiplies", body="2+3 gives 6"),
        config=RunConfig(
            model="mock:deterministic",
            max_repair_attempts=attempts,
            sandbox_backend="local",
            limits=SandboxLimits(timeout_seconds=120, memory_mb=512),
        ),
        settings=settings,
        index_cache={},
    )
    return outcome, adapter


def test_a_fix_with_a_failing_before_test_is_accepted(testless_repo, settings, monkeypatch):
    outcome, adapter = _run(testless_repo, settings, monkeypatch, [FIX + GOOD_TEST], 1)
    assert outcome.state["no_tests"] is True
    assert outcome.summary.status is RunStatus.FIXED
    assert "regression tests" in outcome.state["analysis"]
    assert "This repository has no automated tests" in adapter.prompts[0]


def test_tests_that_pass_on_the_unfixed_code_are_rejected(testless_repo, settings, monkeypatch):
    outcome, _ = _run(
        testless_repo, settings, monkeypatch, [FIX + TRIVIAL_TEST, FIX + GOOD_TEST], 2
    )
    first, second = outcome.state["attempts"]
    assert "already pass on the original" in first.analysis
    assert second.execution is not None and second.execution.validation_passed
    assert outcome.summary.status is RunStatus.FIXED


def test_a_fix_without_any_test_is_rejected(testless_repo, settings, monkeypatch):
    outcome, _ = _run(testless_repo, settings, monkeypatch, [FIX], 1)
    assert "adds none" in outcome.state["attempts"][0].analysis
    assert outcome.summary.status is not RunStatus.FIXED


@pytest.mark.parametrize(
    ("exit_code", "output", "expected"),
    [
        (5, "no tests ran in 0.00s", True),
        (1, "collected 0 items", True),
        (1, "1 failed", False),
        (0, "3 passed", False),
    ],
)
def test_no_tests_detection(exit_code: int, output: str, expected: bool) -> None:
    result = CommandResult(
        kind=CommandKind.BASELINE,
        command="python -m pytest -q",
        exit_code=exit_code,
        status=SandboxStatus.COMPLETED,
        stdout=output,
    )
    assert collected_no_tests(result) is expected
