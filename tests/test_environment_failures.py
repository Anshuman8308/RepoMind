"""A broken environment is not a reproduced bug.

Shaped like a real failure: a tool repository whose root suite needs a package
the sandbox lacks, with a self-contained example project (and the bug) nested
inside. The run must test the nested project, or stop before any model call.
"""

from __future__ import annotations

import json
import textwrap
from pathlib import Path

import pytest
from patchpilot_agent import run_agent
from patchpilot_agent import runner as runner_module
from patchpilot_agent.commands import missing_dependency, subproject_for
from patchpilot_core.enums import RunStatus, StopReason
from patchpilot_core.models import (
    ChatMessage,
    IssueSpec,
    LLMResponse,
    RepositorySpec,
    RunConfig,
    SandboxLimits,
    TokenUsage,
)

FIX = (
    "--- a/benchmark/toy/toykit/math_ops.py\n+++ b/benchmark/toy/toykit/math_ops.py\n"
    "@@ -1,5 +1,5 @@\n def factorial(n):\n-    result = 0\n+    result = 1\n"
    "     for i in range(2, n + 1):\n         result *= i\n     return result\n"
)
PLAN = json.dumps(
    {
        "root_cause": "factorial starts its accumulator at 0, so every product is 0.",
        "files_to_change": ["benchmark/toy/toykit/math_ops.py"],
        "tests_to_run": [],
        "patch_strategy": "Initialise the accumulator to 1.",
        "confidence": 0.95,
    }
)


class Scripted:
    def __init__(self) -> None:
        self.name = "scripted"
        self.model = "scripted"
        self.calls = 0

    def complete(self, messages: list[ChatMessage], **_: object) -> LLMResponse:
        self.calls += 1
        text = PLAN if "RepoMind-Task: PLAN" in messages[-1].content else FIX
        return LLMResponse(text=text, model="scripted", usage=TokenUsage(), latency_ms=1)


def write(root: Path, files: dict[str, str]) -> Path:
    for relative, body in files.items():
        target = root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(textwrap.dedent(body).lstrip(), encoding="utf-8")
    return root


@pytest.fixture
def tool_repo(tmp_path: Path) -> Path:
    return write(
        tmp_path / "patch",
        {
            "tool/__init__.py": "",
            "tool/config.py": "import a_package_nobody_installed  # noqa\n",
            "tests/conftest.py": "from tool import config  # noqa\n",
            "tests/test_tool.py": "def test_ok():\n    assert True\n",
            "benchmark/toy/conftest.py": "",
            "benchmark/toy/toykit/__init__.py": "",
            "benchmark/toy/toykit/math_ops.py": """
                def factorial(n):
                    result = 0
                    for i in range(2, n + 1):
                        result *= i
                    return result
            """,
            "benchmark/toy/tests/test_math_ops.py": """
                from toykit.math_ops import factorial

                def test_factorial():
                    assert factorial(5) == 120
            """,
        },
    )


def run(repo: Path, settings, monkeypatch, issue: str) -> tuple:
    adapter = Scripted()
    monkeypatch.setattr(runner_module, "build_adapter", lambda model, settings=None: adapter)
    outcome = run_agent(
        repository=RepositorySpec(url=str(repo)),
        issue=IssueSpec(source="manual", title="factorial returns 0", body=issue),
        config=RunConfig(
            model="mock:deterministic",
            max_repair_attempts=1,
            sandbox_backend="local",
            limits=SandboxLimits(timeout_seconds=120, memory_mb=512),
        ),
        settings=settings,
        index_cache={},
    )
    return outcome, adapter


def test_the_suite_of_the_project_the_issue_names_is_used(tool_repo, settings, monkeypatch):
    outcome, _ = run(
        tool_repo, settings, monkeypatch, "Target directory: benchmark/toy. factorial(5) is 0."
    )
    assert outcome.state["commands"]["test"].startswith("cd benchmark/toy && ")
    assert outcome.state["baseline_reproduced"] is True
    assert outcome.summary.status is RunStatus.FIXED


def test_a_broken_environment_stops_before_any_model_call(tool_repo, settings, monkeypatch):
    outcome, adapter = run(tool_repo, settings, monkeypatch, "Something is wrong somewhere.")
    assert outcome.summary.status is RunStatus.ERROR
    assert outcome.summary.stop_reason is StopReason.SETUP_FAILED
    assert "a_package_nobody_installed" in (outcome.summary.error or "")
    assert "no model was called" in (outcome.summary.error or "")
    assert adapter.calls == 0


class TestDetection:
    def test_only_modules_outside_the_repository_count_as_missing(self, tool_repo) -> None:
        assert (
            missing_dependency("ModuleNotFoundError: No module named 'dotenv'", tool_repo)
            == "dotenv"
        )
        assert (
            missing_dependency("ModuleNotFoundError: No module named 'tool.x'", tool_repo) is None
        )
        assert missing_dependency("AssertionError: assert 0 == 120", tool_repo) is None

    @pytest.mark.parametrize(
        ("text", "expected"),
        [
            ("Target directory: `benchmark/toy`", "benchmark/toy"),
            ("the bug is in benchmark/toy/toykit/math_ops.py", "benchmark/toy"),
            ("toykit/math_ops.py returns 0", "benchmark/toy"),
            ("the CLI crashes on start", None),
        ],
    )
    def test_the_subproject_is_found_from_the_issue(self, tool_repo, text, expected) -> None:
        assert subproject_for(tool_repo, text) == expected


@pytest.fixture
def benchmark_repo(tmp_path: Path) -> Path:
    """A tool whose root suite is fine and excludes a bundled benchmark project
    in which *every* module has a planted bug -- like a bug-fixing benchmark."""
    return write(
        tmp_path / "tool",
        {
            "pytest.ini": "[pytest]\ntestpaths = tests\n",
            "tests/test_tool.py": "def test_ok():\n    assert True\n",
            "benchmark/toy/conftest.py": "",
            "benchmark/toy/toykit/__init__.py": "",
            "benchmark/toy/toykit/math_ops.py": """
                def factorial(n):
                    result = 0
                    for i in range(2, n + 1):
                        result *= i
                    return result
            """,
            "benchmark/toy/toykit/strings.py": """
                def shout(text):
                    return text.lower()
            """,
            "benchmark/toy/tests/test_math_ops.py": """
                from toykit.math_ops import factorial

                def test_factorial():
                    assert factorial(5) == 120
            """,
            "benchmark/toy/tests/test_strings.py": """
                from toykit.strings import shout

                def test_shout():
                    assert shout("hi") == "HI"
            """,
        },
    )


def test_unrelated_failures_that_were_already_there_do_not_block_a_fix(
    benchmark_repo, settings, monkeypatch
):
    outcome, _ = run(
        benchmark_repo, settings, monkeypatch, "factorial in benchmark/toy returns 0 for 5."
    )
    # The root suite would have passed (it does not even collect the toy tests).
    assert outcome.state["commands"]["test"].startswith("cd benchmark/toy && ")
    assert sorted(outcome.state["baseline_failures"]) == [
        "tests/test_math_ops.py::test_factorial",
        "tests/test_strings.py::test_shout",
    ]
    assert outcome.summary.status is RunStatus.FIXED
    assert "tests/test_math_ops.py::test_factorial" in outcome.state["analysis"]
    assert "unrelated" in outcome.state["analysis"]


def test_a_patch_that_breaks_a_passing_test_is_not_accepted(benchmark_repo, settings, monkeypatch):
    # Make test_shout pass at baseline, then have the "fix" break it.
    (benchmark_repo / "benchmark/toy/toykit/strings.py").write_text(
        "def shout(text):\n    return text.upper()\n", encoding="utf-8"
    )
    (benchmark_repo / "benchmark/toy/toykit/math_ops.py").write_text(
        "def factorial(n):\n    result = 0\n    for i in range(2, n + 1):\n"
        "        result *= i\n    return result\n",
        encoding="utf-8",
    )
    breaking = FIX + (
        "--- a/benchmark/toy/toykit/strings.py\n+++ b/benchmark/toy/toykit/strings.py\n"
        "@@ -1,2 +1,2 @@\n def shout(text):\n-    return text.upper()\n+    return text\n"
    )
    monkeypatch.setattr(Scripted, "complete", _scripted_with(breaking))
    outcome, _ = run(benchmark_repo, settings, monkeypatch, "factorial in benchmark/toy is 0.")
    assert outcome.summary.status is not RunStatus.FIXED
    assert "broke 1 test(s) that passed before" in outcome.state["analysis"]


def _scripted_with(diff: str):
    def complete(self, messages, **_):
        self.calls += 1
        text = PLAN if "RepoMind-Task: PLAN" in messages[-1].content else diff
        return LLMResponse(text=text, model="scripted", usage=TokenUsage(), latency_ms=1)

    return complete


def test_targeted_tests_are_relative_to_a_scoped_directory() -> None:
    from patchpilot_agent.commands import targeted_test_command
    from patchpilot_core.models import RepairPlan

    plan = RepairPlan(
        root_cause="factorial starts at zero",
        patch_strategy="start the product at one",
        tests_to_run=["benchmark/toy/tests/test_math_ops.py::test_factorial"],
    )
    assert targeted_test_command("cd benchmark/toy && python -m pytest -q", plan) == (
        "cd benchmark/toy && python -m pytest -q tests/test_math_ops.py::test_factorial"
    )
