"""Bug hunts: ranking, discovery checks, the API, and setup-only network access."""

from __future__ import annotations

import json
import textwrap
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from patchpilot_agent import discover, rank_files
from patchpilot_agent.hunt import HUNT_LABEL, Finding
from patchpilot_api.db import reset_engine, session_scope
from patchpilot_api.main import create_app
from patchpilot_core.config import get_settings
from patchpilot_core.enums import CommandKind, JobType, SandboxStatus
from patchpilot_core.models import ChatMessage, CommandSpec, LLMResponse, SandboxLimits, TokenUsage
from patchpilot_sandbox import DockerSandbox

BUGGY = textwrap.dedent(
    """\
    def add_numbers(a, b):
        return a * b


    def is_even(n):
        if n % 2 == 1:
            return True
        return False
    """
)


class Reviewer:
    """A scripted reviewer: returns a fixed JSON reply to discovery prompts."""

    def __init__(self, reply: dict[str, Any] | str) -> None:
        self.reply = reply if isinstance(reply, str) else json.dumps(reply)
        self.prompts: list[str] = []
        self.name = "scripted"
        self.model = "scripted"

    def complete(self, messages: list[ChatMessage], **_: object) -> LLMResponse:
        self.prompts.append(messages[-1].content)
        return LLMResponse(
            text=self.reply,
            model="scripted",
            usage=TokenUsage(input_tokens=100, output_tokens=20),
            latency_ms=1,
        )


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "lib"
    (root / "pkg").mkdir(parents=True)
    (root / "pkg" / "maths.py").write_text(BUGGY, encoding="utf-8")
    (root / "pkg" / "constants.py").write_text("PI = 3.14\n", encoding="utf-8")
    (root / "pkg" / "tested.py").write_text("def f(x):\n    return x\n", encoding="utf-8")
    (root / "tests").mkdir()
    (root / "tests" / "test_tested.py").write_text(
        "from pkg.tested import f\n\ndef test_f():\n    assert f(1) == 1\n", encoding="utf-8"
    )
    return root


def claim(**overrides: Any) -> dict[str, Any]:
    base = {
        "path": "pkg/maths.py",
        "line": 2,
        "symbol": "add_numbers",
        "title": "add_numbers multiplies instead of adding",
        "description": "The function is named add_numbers but returns a * b.",
        "expected": "add_numbers(2, 3) == 5",
        "evidence": "line 2: return a * b",
        "confidence": 0.95,
    }
    base.update(overrides)
    return base


class TestRanking:
    def test_tests_and_function_free_modules_are_not_reviewed(self, repo: Path) -> None:
        paths = [item.path for item in rank_files(repo)]
        assert "pkg/maths.py" in paths
        assert "pkg/constants.py" not in paths
        assert not any(path.startswith("tests/") for path in paths)

    def test_untested_code_ranks_above_tested_code(self, repo: Path) -> None:
        ranked = {item.path: item for item in rank_files(repo)}
        assert "no test mentions it" in ranked["pkg/maths.py"].reasons
        assert "no test mentions it" not in ranked["pkg/tested.py"].reasons
        assert ranked["pkg/maths.py"].score > ranked["pkg/tested.py"].score


class TestDiscovery:
    def test_a_grounded_claim_becomes_a_finding(self, repo: Path) -> None:
        reviewer = Reviewer({"findings": [claim()]})
        report = discover(repo, reviewer)
        (finding,) = report.findings
        assert (finding.path, finding.symbol, finding.line) == ("pkg/maths.py", "add_numbers", 2)
        assert "   1| def add_numbers(a, b):" in reviewer.prompts[0]  # numbered lines
        assert report.usage.input_tokens == 100

    def test_invented_or_vague_claims_are_dropped(self, repo: Path) -> None:
        reviewer = Reviewer(
            {
                "findings": [
                    claim(path="pkg/ghost.py"),
                    claim(title="bad", description="x"),
                    claim(symbol="nope", line=999),
                ]
            }
        )
        report = discover(repo, reviewer)
        assert report.findings == []
        assert len(report.rejected) == 3

    def test_the_symbol_is_inferred_from_the_line_and_duplicates_merge(self, repo: Path) -> None:
        reviewer = Reviewer(
            {
                "findings": [
                    claim(symbol="", line=6, title="is_even is inverted", confidence=0.6),
                    claim(symbol="is_even", line=6, title="is_even is inverted", confidence=0.9),
                ]
            }
        )
        (finding,) = discover(repo, reviewer).findings
        assert finding.symbol == "is_even"
        assert finding.confidence == 0.9

    def test_a_reply_that_is_not_json_is_reported_not_fatal(self, repo: Path) -> None:
        report = discover(repo, Reviewer("I think the code looks fine overall."))
        assert report.findings == []
        assert any("not JSON" in reason for reason in report.rejected)

    def test_a_focus_hint_reaches_the_model(self, repo: Path) -> None:
        reviewer = Reviewer({"findings": []})
        discover(repo, reviewer, focus="parity checks")
        assert "parity checks" in reviewer.prompts[0]

    def test_a_finding_becomes_a_labelled_issue(self) -> None:
        finding = Finding(
            path="pkg/maths.py",
            line=2,
            symbol="add_numbers",
            title="add_numbers multiplies",
            description="returns a * b",
            expected="5",
            evidence="line 2",
            confidence=0.9,
        )
        issue = finding.to_issue()
        assert HUNT_LABEL in issue.labels
        assert "pkg/maths.py" in issue.body and "unverified" in issue.body


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    reset_engine()
    settings = get_settings()
    settings.ensure_dirs()
    app = create_app(settings, start_worker=False)
    with TestClient(app) as test_client:
        yield test_client
    reset_engine()


class TestHuntApi:
    def test_a_hunt_needs_no_issue_and_queues_one_verified_run_per_finding(
        self, client: TestClient, repo: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from patchpilot_agent.adapters import factory
        from patchpilot_api import services
        from patchpilot_api.orm import Job, Run

        created = client.post(
            "/api/v1/hunts",
            json={
                "repository_url": str(repo),
                "model": "mock:deterministic",
                "sandbox_backend": "local",
                "max_findings": 2,
            },
        )
        assert created.status_code == 202, created.text
        hunt = created.json()
        assert hunt["status"] == "queued" and hunt["runs"] == []

        monkeypatch.setattr(
            factory, "build_adapter", lambda model, settings=None: Reviewer({"findings": [claim()]})
        )
        settings = get_settings()
        with session_scope(settings) as session:
            job = session.get(Job, hunt["id"])
            assert job is not None and job.type == str(JobType.BUG_HUNT)
            payload = dict(job.payload)
        result = services.execute_hunt(payload, settings)
        with session_scope(settings) as session:
            job = session.get(Job, hunt["id"])
            job.status = "succeeded"
            job.result = result
            run = session.get(Run, result["runs"][0]["run_id"])
            assert run is not None
            assert run.config["require_regression_test"] is True

        detail = client.get(f"/api/v1/hunts/{hunt['id']}").json()
        assert detail["files_scanned"] == ["pkg/maths.py", "pkg/tested.py"]
        assert len(detail["runs"]) == 1
        assert detail["runs"][0]["finding"]["symbol"] == "add_numbers"
        assert detail["verified"] == 0
        assert [item["id"] for item in client.get("/api/v1/hunts").json()] == [hunt["id"]]

    def test_an_unknown_hunt_is_404(self, client: TestClient) -> None:
        assert client.get("/api/v1/hunts/job_missing").status_code == 404


class _Completed:
    def __init__(self, stdout: str = "", returncode: int = 0) -> None:
        self.stdout = stdout
        self.stderr = ""
        self.returncode = returncode


class TestSetupOnlyNetwork:
    def _sandbox(self, monkeypatch: pytest.MonkeyPatch, networks_after: str) -> tuple:
        sandbox = DockerSandbox("img")
        calls: list[list[str]] = []

        def fake_docker(*args: str, timeout: int = 0) -> _Completed:
            calls.append(list(args))
            if args[0] == "inspect":
                return _Completed(networks_after)
            return _Completed("ok")

        monkeypatch.setattr(sandbox, "_docker", fake_docker)
        monkeypatch.setattr(sandbox, "available", lambda: (True, "fake"))
        monkeypatch.setattr(sandbox, "_image_present", lambda: True)
        monkeypatch.setattr(sandbox, "_copy_workspace", lambda *a, **k: None)
        return sandbox, calls

    COMMANDS = [
        CommandSpec(kind=CommandKind.SETUP, command="pip install -r requirements.txt"),
        CommandSpec(kind=CommandKind.TEST, command="pytest"),
    ]

    def test_setup_gets_the_network_and_tests_do_not(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        sandbox, calls = self._sandbox(monkeypatch, "{}")
        execution = sandbox.run(tmp_path, self.COMMANDS, limits=SandboxLimits(setup_network=True))
        assert execution.status is SandboxStatus.COMPLETED
        verbs = [call[0] if call[0] != "network" else "disconnect" for call in calls]
        assert verbs[:6] == ["run", "exec", "exec", "disconnect", "inspect", "exec"]
        assert "--network bridge" in " ".join(calls[0])
        mkdir, setup_exec, test_exec = calls[1], calls[2], calls[5]
        assert mkdir[-3:-1] == ["mkdir", "-p"]
        assert setup_exec[-1].startswith("pip install") and test_exec[-1] == "pytest"
        # pip's scratch space is in the workspace, not the small /tmp tmpfs.
        assert any(arg.startswith("TMPDIR=/workspace/") for arg in setup_exec)
        assert "PIP_NO_CACHE_DIR=1" in setup_exec
        assert any("PYTHONUSERBASE=" in arg for arg in test_exec)

    def test_it_fails_closed_when_the_network_cannot_be_cut(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        sandbox, calls = self._sandbox(monkeypatch, '{"bridge":{}}')
        execution = sandbox.run(tmp_path, self.COMMANDS, limits=SandboxLimits(setup_network=True))
        assert execution.status is SandboxStatus.SETUP_FAILED
        assert "still had network" in (execution.error or "")
        assert not any(call[0] == "exec" and call[-1] == "pytest" for call in calls)

    def test_without_the_setting_nothing_gets_the_network(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        sandbox, calls = self._sandbox(monkeypatch, "{}")
        sandbox.run(tmp_path, self.COMMANDS, limits=SandboxLimits())
        assert "--network none" in " ".join(calls[0])
        assert not any(call[0] == "network" for call in calls)


def test_dependency_setup_command(tmp_path: Path) -> None:
    from patchpilot_agent.commands import dependency_setup_command

    assert dependency_setup_command(tmp_path) is None
    (tmp_path / "requirements.txt").write_text("six\n", encoding="utf-8")
    (tmp_path / "pyproject.toml").write_text("[project]\nname='x'\n", encoding="utf-8")
    command = dependency_setup_command(tmp_path)
    assert command is not None
    assert "pip install -q -r requirements.txt" in command
    assert "pip install -q -e ." in command


def test_findings_in_one_file_are_verified_together() -> None:
    from patchpilot_agent.hunt import group_findings

    def finding(path: str, symbol: str, confidence: float) -> Finding:
        return Finding(
            path, 1, symbol, f"{symbol} is wrong", "a long description", "", "", confidence
        )

    groups = group_findings(
        [finding("a.py", "f", 0.5), finding("b.py", "g", 0.9), finding("a.py", "h", 0.6)]
    )
    assert [(g.path, [f.symbol for f in g.findings]) for g in groups] == [
        ("b.py", ["g"]),
        ("a.py", ["f", "h"]),
    ]
    issue = groups[1].to_issue()
    assert issue.title == "2 suspected defects in a.py"
    assert "f is wrong" in issue.body and "h is wrong" in issue.body


def test_a_used_up_daily_quota_is_recognised() -> None:
    from patchpilot_agent.hunt import is_quota_exhausted

    assert is_quota_exhausted("groq returned HTTP 429: ... on tokens per day (TPD): Limit 200000")
    assert not is_quota_exhausted("groq returned HTTP 429: ... tokens per minute (TPM)")
    assert not is_quota_exhausted(None)
