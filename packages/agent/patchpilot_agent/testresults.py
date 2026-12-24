"""Per-test outcomes from pytest output, for judging a patch test by test.

"The suite passes" is the wrong bar for a repository that already has failing
tests unrelated to the issue -- a benchmark of planted bugs, or any real
project with a red test. The fair question is the one SWE-bench asks: did the
tests that failed because of this bug start passing, and did anything that
passed before start failing? That needs the individual failing test ids, which
pytest prints in its short summary.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

_FAILED_RE = re.compile(r"^(?:FAILED|ERROR) (\S+?\.py(?:::\S+?)?)(?: - .*)?$", re.MULTILINE)
_COUNT_RE = re.compile(r"(\d+) (failed|errors?|passed)\b")
_SUMMARY_RE = re.compile(r"^=*\s*(?:\d+ \w+(?:, )?)+.* in [\d.]+s\b.*$", re.MULTILINE)


@dataclass(frozen=True, slots=True)
class TestOutcome:
    failed: frozenset[str]
    passed_count: int


def parse_pytest(output: str) -> TestOutcome | None:
    """The failing test ids, or ``None`` when the output cannot be trusted.

    Trusted only when the number of ids listed matches pytest's own
    "N failed, M errors" summary, so truncated output never makes a patch look
    better than it is.
    """
    summaries = _SUMMARY_RE.findall(output)
    if not summaries:
        return None
    counts: dict[str, int] = {}
    for number, kind in _COUNT_RE.findall(summaries[-1]):
        key = "error" if kind.startswith("error") else kind
        counts[key] = counts.get(key, 0) + int(number)
    failed = frozenset(match.group(1) for match in _FAILED_RE.finditer(output))
    if len(failed) != counts.get("failed", 0) + counts.get("error", 0):
        return None
    return TestOutcome(failed=failed, passed_count=counts.get("passed", 0))


def belongs_to(test_id: str, files: list[str]) -> bool:
    """Whether a pytest id (relative to where pytest ran) is in one of ``files``
    (relative to the repository root)."""
    path = test_id.split("::", 1)[0]
    return any(file == path or file.endswith(f"/{path}") for file in files)
