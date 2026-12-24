"""A rule-based repair baseline: what ``mock:heuristic`` uses instead of a model.

The other mock variants replay a scripted answer key, so they can only "fix" the
three fixture repositories and their pass rate measures the harness. This module
reads **no answer key**. It works the way classic automated program repair
tools do:

1. **Parse the failing output** in the prompt: exception types, traceback frames
   (``path:line``) and the ``FAILED path::test`` summary lines.
2. **Localise**: traceback frames in non-test files are the strongest signal;
   functions the failing tests call (and the functions those call) come next.
3. **Mutate**: apply a small catalogue of bug-fix operators to the suspicious
   lines -- a zero-division guard, a shift from a 1-indexed parameter to a
   0-indexed offset, a ``dict.get`` for a ``KeyError``, a promise in a docstring
   that the code does not keep, and lower-prior boundary tweaks.
4. **Rank** each candidate by location strength times operator prior.

The repair loop then does the expensive part: attempt *N* emits the *N*-th best
untried candidate, the sandbox runs the tests, and a failure costs one attempt.
That makes this a real, if narrow, baseline: it can fix bugs in repositories it
has never seen, and when no operator fits it says so instead of guessing.

It is still not a model. It reads the bound workspace directly, has no notion
of intent beyond its operators, and only understands Python.
"""

from __future__ import annotations

import ast
import re
from dataclasses import dataclass, field
from pathlib import Path

from patchpilot_core.diffutil import make_unified_diff

# ------------------------------------------------------------------ parsing

_FAILURE_SECTION_RE = re.compile(r"## Failing command output\n```\n(?P<body>.*?)\n```", re.DOTALL)
_FRAME_RE = re.compile(r"^(?P<path>[^\s:]+\.py):(?P<line>\d+):(?: (?P<rest>.*))?$", re.MULTILINE)
_EXCEPTION_RE = re.compile(r"^E\s+(?P<exc>[A-Z]\w*(?:Error|Exception))\b", re.MULTILINE)
_FAILED_RE = re.compile(r"^(?:FAILED|ERROR) (?P<path>[^\s:]+\.py)::(?P<test>[\w.]+)", re.MULTILINE)

_SKIP_DIRS = {".git", ".hg", ".venv", "venv", "env", "node_modules", "__pycache__", "build", "dist"}
_MAX_FILES = 400
_MAX_FILE_BYTES = 256 * 1024
_ONE_BASED_DOC_RE = re.compile(r"\b(?:1|one)[- ](?:indexed|based)\b", re.IGNORECASE)
_PUNCTUATION_DOC_RE = re.compile(
    r"punctuation\b[^.]*\b(?:remov|strip)|(?:remov|strip)\w*\b[^.]*\bpunctuation", re.IGNORECASE
)
_PUNCTUATION_LITERAL = repr("!\"#$%&'()*+,-./:;<=>?@[\\]^_`{|}~")


def is_test_path(path: str) -> bool:
    parts = Path(path).parts
    name = parts[-1] if parts else path
    return (
        any(part in ("tests", "test", "testing") for part in parts[:-1])
        or name.startswith("test_")
        or name.endswith("_test.py")
        or name == "conftest.py"
    )


@dataclass(slots=True)
class FailureSignals:
    """What the failing command output says, reduced to what localisation needs."""

    exceptions: set[str] = field(default_factory=set)
    # (path, line) of traceback frames in non-test files, deepest first.
    source_frames: list[tuple[str, int]] = field(default_factory=list)
    failing_tests: list[tuple[str, str]] = field(default_factory=list)
    mentions_none: bool = False

    @property
    def empty(self) -> bool:
        return not (self.exceptions or self.source_frames or self.failing_tests)


def parse_failure(prompt: str) -> FailureSignals:
    """Extract signals from the *first* failing-output section of a prompt.

    The first section is the baseline run on the unmodified repository; later
    sections in the attempt history describe failures of patched copies and
    would point the localiser at the baseline's own wrong guesses.
    """
    match = _FAILURE_SECTION_RE.search(prompt)
    signals = FailureSignals()
    if match is None:
        return signals
    body = match.group("body")
    signals.exceptions = {m.group("exc") for m in _EXCEPTION_RE.finditer(body)}
    signals.mentions_none = "'NoneType'" in body
    frames: list[tuple[str, int]] = []
    for frame in _FRAME_RE.finditer(body):
        path = frame.group("path").lstrip("./")
        if is_test_path(path):
            continue
        location = (path, int(frame.group("line")))
        # The frame that names the exception is where it was raised: deepest.
        rest = (frame.group("rest") or "").strip()
        if rest and not rest.startswith("in "):
            frames.insert(0, location)
        elif location not in frames:
            frames.append(location)
    signals.source_frames = list(dict.fromkeys(frames))
    signals.failing_tests = list(
        dict.fromkeys(
            (m.group("path").lstrip("./"), m.group("test")) for m in _FAILED_RE.finditer(body)
        )
    )
    return signals


# ------------------------------------------------------------ the candidate


@dataclass(frozen=True, slots=True)
class Candidate:
    """One proposed edit: replace a single line of a file with new lines."""

    path: str
    line: int  # 1-based
    replacement: tuple[str, ...]
    operator: str
    rationale: str
    strategy: str
    score: float

    @property
    def key(self) -> tuple[str, int, tuple[str, ...]]:
        return (self.path, self.line, self.replacement)

    def render(self, workspace: Path) -> str:
        before = (workspace / self.path).read_text(encoding="utf-8")
        lines = before.splitlines(keepends=True)
        if not 1 <= self.line <= len(lines):
            return ""
        newline = "\n" if lines[self.line - 1].endswith("\n") else ""
        lines[self.line - 1 : self.line] = [text + "\n" for text in self.replacement[:-1]] + [
            self.replacement[-1] + newline
        ]
        return make_unified_diff(self.path, before, "".join(lines))


# --------------------------------------------------------------- the index


@dataclass(slots=True)
class _Function:
    path: str
    node: ast.FunctionDef | ast.AsyncFunctionDef
    lines: list[str]

    @property
    def docstring(self) -> str:
        return ast.get_docstring(self.node) or ""

    def calls(self) -> set[str]:
        names: set[str] = set()
        for node in ast.walk(self.node):
            if isinstance(node, ast.Call):
                if isinstance(node.func, ast.Name):
                    names.add(node.func.id)
                elif isinstance(node.func, ast.Attribute):
                    names.add(node.func.attr)
        return names

    def contains(self, line: int) -> bool:
        end = self.node.end_lineno or self.node.lineno
        return self.node.lineno <= line <= end


class _CodeIndex:
    """Every function in the workspace's Python files, parsed once."""

    def __init__(self, workspace: Path) -> None:
        self.workspace = workspace
        self.functions: list[_Function] = []
        self.by_name: dict[str, list[_Function]] = {}
        self.sources: dict[str, list[str]] = {}
        for file in self._python_files():
            rel = file.relative_to(workspace).as_posix()
            try:
                text = file.read_text(encoding="utf-8")
                tree = ast.parse(text)
            except (OSError, UnicodeDecodeError, SyntaxError, ValueError):
                continue
            lines = text.splitlines()
            self.sources[rel] = lines
            for node in ast.walk(tree):
                if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                    function = _Function(rel, node, lines)
                    self.functions.append(function)
                    self.by_name.setdefault(node.name, []).append(function)

    def _python_files(self) -> list[Path]:
        found: list[Path] = []
        stack = [self.workspace]
        while stack and len(found) < _MAX_FILES:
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
                    try:
                        if entry.stat().st_size <= _MAX_FILE_BYTES:
                            found.append(entry)
                    except OSError:
                        continue
        return found

    def enclosing(self, path: str, line: int) -> _Function | None:
        best: _Function | None = None
        for function in self.functions:
            if (
                function.path == path
                and function.contains(line)
                and (best is None or function.node.lineno > best.node.lineno)
            ):
                best = function
        return best

    def source_functions(self, name: str) -> list[_Function]:
        return [f for f in self.by_name.get(name, []) if not is_test_path(f.path)]


# ---------------------------------------------------------------- operators


def _indent(text: str) -> str:
    return text[: len(text) - len(text.lstrip())]


def _segment(lines: list[str], node: ast.AST) -> str | None:
    lineno = getattr(node, "lineno", None)
    end_lineno = getattr(node, "end_lineno", None)
    col = getattr(node, "col_offset", None)
    end_col = getattr(node, "end_col_offset", None)
    if lineno is None or lineno != end_lineno or col is None or end_col is None:
        return None
    return lines[lineno - 1][col:end_col]


def _replace_segment(line: str, node: ast.AST, new: str) -> str:
    col = node.col_offset  # type: ignore[attr-defined]
    end = node.end_col_offset  # type: ignore[attr-defined]
    return line[:col] + new + line[end:]


def _zero_default(function: _Function) -> str:
    returns = function.node.returns
    annotation = ast.unparse(returns) if returns is not None else ""
    if annotation == "float":
        return "0.0"
    if annotation == "int":
        return "0"
    if "0.0" in function.docstring:
        return "0.0"
    return "None"


def _guard_zero_division(function: _Function, line: int) -> list[tuple[tuple[str, ...], str, str]]:
    """Return early when the denominator of a division on ``line`` is zero."""
    proposals: list[tuple[tuple[str, ...], str, str]] = []
    for statement in ast.walk(function.node):
        if not isinstance(statement, ast.Return) or statement.lineno != line:
            continue
        for node in ast.walk(statement):
            if isinstance(node, ast.BinOp) and isinstance(
                node.op, ast.Div | ast.FloorDiv | ast.Mod
            ):
                denominator = _segment(function.lines, node.right)
                if not denominator or isinstance(node.right, ast.Constant):
                    continue
                original = function.lines[line - 1]
                pad = _indent(original)
                step = "    "
                default = _zero_default(function)
                proposals.append(
                    (
                        (f"{pad}if {denominator} == 0:", f"{pad}{step}return {default}", original),
                        f"`{function.node.name}()` divides by `{denominator}` without checking for "
                        f"zero, so a zero denominator raises ZeroDivisionError.",
                        f"Return {default} early when `{denominator}` is zero and leave the "
                        f"arithmetic path untouched.",
                    )
                )
    return proposals


def _one_based_params(function: _Function) -> set[str]:
    """Parameters the function validates as 1-based (``if p < 1: raise``)."""
    params = {arg.arg for arg in function.node.args.args + function.node.args.kwonlyargs}
    found: set[str] = set()
    for node in ast.walk(function.node):
        if not isinstance(node, ast.If) or not any(isinstance(s, ast.Raise) for s in node.body):
            continue
        test = node.test
        if (
            isinstance(test, ast.Compare)
            and isinstance(test.left, ast.Name)
            and test.left.id in params
            and len(test.ops) == 1
            and isinstance(test.comparators[0], ast.Constant)
        ):
            op, bound = test.ops[0], test.comparators[0].value
            if (isinstance(op, ast.Lt) and bound == 1) or (isinstance(op, ast.LtE) and bound == 0):
                found.add(test.left.id)
    return found


def _shift_one_based(function: _Function) -> list[tuple[int, tuple[str, ...], str, str, float]]:
    """Use ``(p - 1)`` where a 1-indexed parameter ``p`` is used as an offset."""
    one_based = _one_based_params(function)
    documented = bool(_ONE_BASED_DOC_RE.search(function.docstring))
    if documented and not one_based:
        one_based = {
            arg.arg
            for arg in function.node.args.args
            if arg.arg in ("page", "index", "position", "number", "n")
        }
    proposals: list[tuple[int, tuple[str, ...], str, str, float]] = []
    for node in ast.walk(function.node):
        targets: list[ast.AST] = []
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Mult):
            targets = [node.left, node.right]
        elif isinstance(node, ast.Subscript) and isinstance(node.ctx, ast.Load):
            targets = [node.slice]
        for target in targets:
            if not (isinstance(target, ast.Name) and target.id in one_based):
                continue
            line = target.lineno
            original = function.lines[line - 1]
            name = target.id
            prior = 0.92 if documented else 0.8
            proposals.append(
                (
                    line,
                    (_replace_segment(original, target, f"({name} - 1)"),),
                    f"`{name}` is validated as 1-indexed in `{function.node.name}()`, but it is "
                    f"used directly as a 0-indexed offset, so every result is shifted by one.",
                    f"Convert `{name}` to a 0-indexed offset with `({name} - 1)` where it is "
                    f"used to compute a position.",
                    prior,
                )
            )
    return proposals


def _dict_get(function: _Function, line: int) -> list[tuple[tuple[str, ...], str, str]]:
    """``mapping[key]`` -> ``mapping.get(key)`` on a line that raised KeyError."""
    proposals: list[tuple[tuple[str, ...], str, str]] = []
    original = function.lines[line - 1]
    for node in ast.walk(function.node):
        if (
            isinstance(node, ast.Subscript)
            and isinstance(node.ctx, ast.Load)
            and node.lineno == line
            and not isinstance(node.slice, ast.Slice)
        ):
            mapping = _segment(function.lines, node.value)
            key = _segment(function.lines, node.slice)
            if mapping and key:
                proposals.append(
                    (
                        (_replace_segment(original, node, f"{mapping}.get({key})"),),
                        f"`{mapping}[{key}]` raises KeyError when the key is absent.",
                        f"Look the key up with `{mapping}.get({key})` so a missing key "
                        "yields None.",
                    )
                )
    return proposals


def _docstring_contract(function: _Function) -> list[tuple[int, tuple[str, ...], str, str]]:
    """A docstring promises punctuation is stripped; the returned string is not."""
    if not _PUNCTUATION_DOC_RE.search(function.docstring):
        return []
    proposals: list[tuple[int, tuple[str, ...], str, str]] = []
    for node in ast.walk(function.node):
        if not isinstance(node, ast.Return) or node.value is None:
            continue
        value = node.value
        segment = _segment(function.lines, value)
        if not segment or "strip(" in segment:
            continue
        if not (isinstance(value, ast.Call) and isinstance(value.func, ast.Attribute)):
            continue
        if value.func.attr not in ("lower", "upper", "casefold", "strip", "lstrip", "rstrip"):
            continue
        original = function.lines[node.lineno - 1]
        proposals.append(
            (
                node.lineno,
                (_replace_segment(original, value, f"{segment}.strip({_PUNCTUATION_LITERAL})"),),
                f"The docstring of `{function.node.name}()` promises that surrounding "
                f"punctuation is removed, but the returned value only applies "
                f"`.{value.func.attr}()`.",
                "Strip leading and trailing punctuation from the returned string, as the "
                "docstring documents.",
            )
        )
    return proposals


_FLIPS = {ast.Lt: ("<", "<="), ast.LtE: ("<=", "<"), ast.Gt: (">", ">="), ast.GtE: (">=", ">")}


def _boundary(function: _Function) -> list[tuple[int, tuple[str, ...], str, str]]:
    """Low-prior boundary tweaks: flip a comparison, widen a ``range`` by one."""
    proposals: list[tuple[int, tuple[str, ...], str, str]] = []
    guarded = {
        id(node.test)
        for node in ast.walk(function.node)
        if isinstance(node, ast.If) and all(isinstance(s, ast.Raise) for s in node.body)
    }
    for node in ast.walk(function.node):
        if isinstance(node, ast.Compare) and id(node) not in guarded and len(node.ops) == 1:
            flip = _FLIPS.get(type(node.ops[0]))
            segment = _segment(function.lines, node)
            if flip is None or segment is None:
                continue
            old, new = flip
            pattern = re.compile(rf"(?<![<>=!]){re.escape(old)}(?![<>=])")
            if len(pattern.findall(segment)) != 1:
                continue
            original = function.lines[node.lineno - 1]
            proposals.append(
                (
                    node.lineno,
                    (_replace_segment(original, node, pattern.sub(new, segment)),),
                    f"The boundary check `{segment}` in `{function.node.name}()` may be "
                    "off by one.",
                    f"Change `{old}` to `{new}` in that comparison.",
                )
            )
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "range"
            and len(node.args) == 1
        ):
            bound = _segment(function.lines, node.args[0])
            if bound is None:
                continue
            original = function.lines[node.lineno - 1]
            widened = bound.removesuffix(" - 1") if bound.endswith(" - 1") else f"{bound} + 1"
            proposals.append(
                (
                    node.lineno,
                    (_replace_segment(original, node.args[0], widened),),
                    f"`range({bound})` in `{function.node.name}()` may stop one element early.",
                    f"Iterate over `range({widened})` instead.",
                )
            )
    return proposals


# --------------------------------------------------------------- the engine


class HeuristicRepairer:
    """Localise, mutate and rank. Built once per run against the pristine checkout."""

    def __init__(self, workspace: Path, signals: FailureSignals) -> None:
        self.workspace = workspace
        self.signals = signals
        self._index: _CodeIndex | None = None
        self._candidates: list[Candidate] | None = None

    @property
    def index(self) -> _CodeIndex:
        if self._index is None:
            self._index = _CodeIndex(self.workspace)
        return self._index

    def candidates(self) -> list[Candidate]:
        if self._candidates is None:
            self._candidates = self._rank()
        return self._candidates

    # -------------------------------------------------------- localisation
    def _suspicious(
        self,
    ) -> tuple[dict[int, tuple[_Function, float]], dict[tuple[str, int], float]]:
        """Functions worth mutating, with a location weight, and weighted frame lines."""
        functions: dict[int, tuple[_Function, float]] = {}
        frame_lines: dict[tuple[str, int], float] = {}

        def consider(function: _Function, weight: float) -> None:
            current = functions.get(id(function))
            if current is None or current[1] < weight:
                functions[id(function)] = (function, weight)

        for rank, (path, line) in enumerate(self.signals.source_frames):
            weight = 1.0 if rank == 0 else 0.85
            frame_lines[(path, line)] = max(frame_lines.get((path, line), 0.0), weight)
            enclosing = self.index.enclosing(path, line)
            if enclosing is not None:
                consider(enclosing, weight)

        # Functions the failing tests call, then what those call, a few hops deep:
        # a public API usually reaches the defect through a couple of helpers.
        frontier: set[str] = set()
        for test_path, test_name in self.signals.failing_tests:
            for function in self.index.by_name.get(test_name.split(".")[-1], []):
                if function.path == test_path:
                    frontier |= function.calls()
        seen: set[str] = set()
        for weight in (0.7, 0.6, 0.5, 0.4):
            next_frontier: set[str] = set()
            for name in frontier - seen:
                seen.add(name)
                for function in self.index.source_functions(name):
                    consider(function, weight)
                    next_frontier |= function.calls()
            frontier = next_frontier
        return functions, frame_lines

    # ------------------------------------------------------------- ranking
    def _rank(self) -> list[Candidate]:
        if self.signals.empty:
            return []
        functions, frame_lines = self._suspicious()
        exceptions = self.signals.exceptions
        behavioural = bool(exceptions & {"AssertionError", "IndexError"}) or not exceptions
        found: list[Candidate] = []

        def add(
            function: _Function,
            line: int,
            replacement: tuple[str, ...],
            operator: str,
            rationale: str,
            strategy: str,
            prior: float,
            location: float,
        ) -> None:
            if replacement == (function.lines[line - 1],):
                return
            found.append(
                Candidate(
                    path=function.path,
                    line=line,
                    replacement=replacement,
                    operator=operator,
                    rationale=rationale,
                    strategy=strategy,
                    score=round(prior * location, 4),
                )
            )

        for function, location in functions.values():
            lines_here = [
                ln for (p, ln) in frame_lines if p == function.path and function.contains(ln)
            ]
            if "ZeroDivisionError" in exceptions:
                for line in lines_here:
                    for replacement, why, how in _guard_zero_division(function, line):
                        add(
                            function,
                            line,
                            replacement,
                            "guard-zero-division",
                            why,
                            how,
                            0.95,
                            location,
                        )
            if "KeyError" in exceptions:
                for line in lines_here:
                    for replacement, why, how in _dict_get(function, line):
                        add(function, line, replacement, "dict-get", why, how, 0.8, location)
            if behavioural:
                for line, replacement, why, how, prior in _shift_one_based(function):
                    add(function, line, replacement, "one-based-offset", why, how, prior, location)
                for line, replacement, why, how in _docstring_contract(function):
                    add(function, line, replacement, "docstring-contract", why, how, 0.75, location)
                for line, replacement, why, how in _boundary(function):
                    add(function, line, replacement, "boundary", why, how, 0.3, location)

        unique: dict[tuple[str, int, tuple[str, ...]], Candidate] = {}
        for candidate in found:
            current = unique.get(candidate.key)
            if current is None or current.score < candidate.score:
                unique[candidate.key] = candidate
        return sorted(unique.values(), key=lambda c: (-c.score, c.path, c.line, c.operator))
