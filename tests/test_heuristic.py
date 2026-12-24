"""``mock:heuristic``: a rule-based repair baseline with no answer key.

The fixture repositories prove it can repair the shipped tasks; the
``unseen_repo`` cases prove it is not quietly keyed to them -- each builds a
small repository no scripted solution exists for, with the bug in a different
shape from the fixtures.
"""

from __future__ import annotations

import textwrap
from pathlib import Path

import pytest
from conftest import FIXTURE_REPOS
from patchpilot_agent import MockAdapter, run_agent
from patchpilot_agent.adapters.heuristic import HeuristicRepairer, is_test_path, parse_failure
from patchpilot_core.enums import RunStatus
from patchpilot_core.models import IssueSpec, RepositorySpec, RunConfig, SandboxLimits


def _write(root: Path, files: dict[str, str]) -> Path:
    for rel, body in files.items():
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(textwrap.dedent(body).lstrip(), encoding="utf-8")
    return root


def _run(repo: Path, settings, attempts: int = 3):
    return run_agent(
        repository=RepositorySpec(url=str(repo), name=repo.name),
        issue=IssueSpec(source="manual", title="Tests are failing", body="See the test output."),
        config=RunConfig(
            model="mock:heuristic",
            max_repair_attempts=attempts,
            sandbox_backend="local",
            limits=SandboxLimits(timeout_seconds=120, memory_mb=512),
        ),
        settings=settings,
        index_cache={},
    )


@pytest.fixture(autouse=True)
def _no_answer_key(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Point the solutions directory at nothing: the heuristic must not need it."""
    empty = tmp_path / "no-solutions"
    empty.mkdir()
    monkeypatch.setenv("PATCHPILOT_MOCK_SOLUTIONS_DIR", str(empty))


class TestFailureParsing:
    SAMPLE = """\
## Failing command output
```
>       return totals[name] / count
E       ZeroDivisionError: division by zero
pkg/stats.py:9: ZeroDivisionError
pkg/report.py:4: in render
tests/test_stats.py:5:
=========================== short test summary info ============================
FAILED tests/test_stats.py::test_mean_of_nothing - ZeroDivisionError: division by zero
```

## Previous attempts in this run
```
E       KeyError: 'later'
pkg/other.py:1: KeyError
```
"""

    def test_reads_exceptions_frames_and_failing_tests(self) -> None:
        signals = parse_failure(self.SAMPLE)
        assert signals.exceptions == {"ZeroDivisionError"}
        assert signals.source_frames == [("pkg/stats.py", 9), ("pkg/report.py", 4)]
        assert signals.failing_tests == [("tests/test_stats.py", "test_mean_of_nothing")]

    def test_only_the_baseline_failure_is_used(self) -> None:
        signals = parse_failure(self.SAMPLE)
        assert "KeyError" not in signals.exceptions
        assert ("pkg/other.py", 1) not in signals.source_frames

    def test_no_failure_section_means_no_signals(self) -> None:
        assert parse_failure("## Bug report\nnothing here").empty

    @pytest.mark.parametrize(
        ("path", "expected"),
        [
            ("tests/test_x.py", True),
            ("pkg/test_x.py", True),
            ("pkg/x_test.py", True),
            ("conftest.py", True),
            ("pkg/testing_utils.py", False),
            ("pkg/contest.py", False),
        ],
    )
    def test_test_paths(self, path: str, expected: bool) -> None:
        assert is_test_path(path) is expected


class TestFixtureRepositories:
    @pytest.mark.parametrize("name", ["calc_service", "task_queue", "text_pipeline"])
    def test_repairs_every_shipped_task_without_the_answer_key(
        self, name: str, tmp_path: Path, settings
    ) -> None:
        import shutil

        repo = tmp_path / name
        shutil.copytree(FIXTURE_REPOS / name, repo)
        outcome = _run(repo, settings)
        assert outcome.summary.status is RunStatus.FIXED


class TestUnseenRepositories:
    def test_guards_a_floor_division_in_an_int_function(self, tmp_path: Path, settings) -> None:
        repo = _write(
            tmp_path / "chunks",
            {
                "chunks/__init__.py": "",
                "chunks/sizing.py": """
                    def per_worker(items: int, workers: int) -> int:
                        return items // workers
                """,
                "tests/test_sizing.py": """
                    from chunks.sizing import per_worker

                    def test_even_split():
                        assert per_worker(10, 2) == 5

                    def test_no_workers_means_no_share():
                        assert per_worker(10, 0) == 0
                """,
            },
        )
        outcome = _run(repo, settings)
        assert outcome.summary.status is RunStatus.FIXED

    def test_uses_dict_get_for_a_missing_key(self, tmp_path: Path, settings) -> None:
        repo = _write(
            tmp_path / "prefs",
            {
                "prefs/__init__.py": "",
                "prefs/store.py": """
                    DEFAULTS = {"theme": "dark"}

                    def lookup(name):
                        return DEFAULTS[name]
                """,
                "tests/test_store.py": """
                    from prefs.store import lookup

                    def test_known():
                        assert lookup("theme") == "dark"

                    def test_unknown_is_none():
                        assert lookup("font") is None
                """,
            },
        )
        outcome = _run(repo, settings)
        assert outcome.summary.status is RunStatus.FIXED

    def test_shifts_a_one_based_index_reached_through_a_helper(
        self, tmp_path: Path, settings
    ) -> None:
        repo = _write(
            tmp_path / "playlist",
            {
                "playlist/__init__.py": "",
                "playlist/core.py": """
                    def track(tracks, position):
                        if position < 1:
                            raise ValueError("positions start at 1")
                        return tracks[position]
                """,
                "playlist/api.py": """
                    from playlist.core import track

                    def now_playing(tracks, position):
                        return track(tracks, position).upper()
                """,
                "tests/test_api.py": """
                    from playlist.api import now_playing

                    def test_first_track():
                        assert now_playing(["intro", "verse", "outro"], 1) == "INTRO"
                """,
            },
        )
        outcome = _run(repo, settings)
        assert outcome.summary.status is RunStatus.FIXED

    def test_a_bug_outside_the_catalogue_fails_honestly(self, tmp_path: Path, settings) -> None:
        repo = _write(
            tmp_path / "greeter",
            {
                "greeter/__init__.py": "",
                "greeter/hello.py": """
                    def greet(name: str) -> str:
                        return "Hello " + name
                """,
                "tests/test_hello.py": """
                    from greeter.hello import greet

                    def test_has_a_comma():
                        assert greet("Ada") == "Hello, Ada!"
                """,
            },
        )
        outcome = _run(repo, settings, attempts=2)
        assert outcome.summary.status is not RunStatus.FIXED


class TestCandidateSelection:
    def test_each_attempt_tries_a_different_candidate(self, tmp_path: Path) -> None:
        repo = _write(
            tmp_path / "bounds",
            {
                "bounds/core.py": """
                    def count_up(n):
                        out = []
                        for i in range(n - 1):
                            if i < n:
                                out.append(i)
                        return out
                """,
            },
        )
        adapter = MockAdapter("heuristic")
        adapter.bind_workspace(repo, "sha")
        prompt = (
            "RepoMind-Task: GENERATE_PATCH (attempt {n})\n"
            "## Failing command output\n```\n"
            "E       AssertionError: assert [0, 1] == [0, 1, 2]\n"
            "bounds/core.py:3: AssertionError\n```\n"
        )
        from patchpilot_core.models import ChatMessage

        diffs = [
            adapter.complete([ChatMessage(role="user", content=prompt.format(n=n))]).text
            for n in (1, 2)
        ]
        assert all(d.startswith("diff --git") or d.startswith("---") for d in diffs)
        assert diffs[0] != diffs[1]

    def test_no_signals_means_no_candidates(self, tmp_path: Path) -> None:
        repairer = HeuristicRepairer(tmp_path, parse_failure("no failure output"))
        assert repairer.candidates() == []
