"""Phase 5: honest recovery metric against a corpus of real programs.

The metric answers one question: given the original source of a real
module, compile it, decompile the bytecode back, and measure how much
of the original program came back. Three numbers are reported, from
strictest to loosest, and none of them is allowed to hide the others:

- exact: the reconstructed source parses to an AST identical to the
  original (docstrings removed from both sides, because the compiler
  keeps them as constants and the reconstruction does recover them;
  removing them keeps the comparison about code, not prose).
- statement recovery: the share of original statements (every
  ``ast.stmt`` node at any nesting level) whose exact AST dump appears
  in the reconstruction, counted as a multiset intersection so a
  duplicated statement cannot cover two different originals. A
  statement recovered in a normalised but equivalent form (an ``elif``
  rebuilt as a nested ``if``, for example) does not count here, which
  makes this number a floor, not an estimate of semantic equivalence.
- parseable and complete: whether the reconstruction parses at all,
  and whether reconstruction finished without hitting a barrier.

The bundled corpus is a pinned list of CPython 3.12 standard library
modules, chosen before measuring to span small algorithmic modules,
large data-structure modules and modules known to use constructs the
decompiler does not recover yet (``match`` patterns, async iteration).
Failures stay in the corpus and count as zero recovered statements.
The same command measures any other files or directory, so the number
can be checked against code the author did not pick.
"""

from __future__ import annotations

import ast
import sysconfig
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from .reader import compile_source
from .report import analyze, render_source

# Pinned before measuring. Includes modules expected to fail, so the
# aggregate cannot be inflated by selection after the fact.
STDLIB_CORPUS: tuple[str, ...] = (
    "bisect.py",
    "heapq.py",
    "textwrap.py",
    "string.py",
    "calendar.py",
    "fractions.py",
    "json/decoder.py",
    "statistics.py",
    "urllib/parse.py",
    "collections/__init__.py",
    "random.py",
)


@dataclass(frozen=True)
class FileMetric:
    name: str
    original_statements: int
    recovered_statements: int
    exact: bool
    parseable: bool
    complete: bool
    barriers: tuple[str, ...]

    @property
    def recovery(self) -> float:
        if self.original_statements == 0:
            return 1.0
        return self.recovered_statements / self.original_statements

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "original_statements": self.original_statements,
            "recovered_statements": self.recovered_statements,
            "recovery": round(self.recovery, 4),
            "exact": self.exact,
            "parseable": self.parseable,
            "complete": self.complete,
            "barriers": list(self.barriers),
        }


@dataclass(frozen=True)
class CorpusMetric:
    files: tuple[FileMetric, ...]

    @property
    def original_statements(self) -> int:
        return sum(item.original_statements for item in self.files)

    @property
    def recovered_statements(self) -> int:
        return sum(item.recovered_statements for item in self.files)

    @property
    def recovery(self) -> float:
        if self.original_statements == 0:
            return 1.0
        return self.recovered_statements / self.original_statements

    @property
    def exact_files(self) -> int:
        return sum(1 for item in self.files if item.exact)

    @property
    def parseable_files(self) -> int:
        return sum(1 for item in self.files if item.parseable)

    @property
    def complete_files(self) -> int:
        return sum(1 for item in self.files if item.complete)

    def barrier_histogram(self) -> dict[str, int]:
        counter: Counter[str] = Counter()
        for item in self.files:
            counter.update(item.barriers)
        return dict(sorted(counter.items()))

    def to_dict(self) -> dict:
        return {
            "files": [item.to_dict() for item in self.files],
            "original_statements": self.original_statements,
            "recovered_statements": self.recovered_statements,
            "recovery": round(self.recovery, 4),
            "exact_files": self.exact_files,
            "parseable_files": self.parseable_files,
            "complete_files": self.complete_files,
            "total_files": len(self.files),
            "barriers": self.barrier_histogram(),
        }


def _strip_docstrings(tree: ast.AST) -> ast.AST:
    for node in ast.walk(tree):
        if isinstance(
            node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
        ):
            body = node.body
            if (
                body
                and isinstance(body[0], ast.Expr)
                and isinstance(body[0].value, ast.Constant)
                and isinstance(body[0].value.value, str)
            ):
                node.body = body[1:] or [ast.Pass()]
    return tree


def _statement_dumps(tree: ast.AST) -> Counter[str]:
    return Counter(
        ast.dump(node) for node in ast.walk(tree) if isinstance(node, ast.stmt)
    )


def measure_source(source: str, name: str = "<source>") -> FileMetric:
    """Compile ``source``, decompile it back and measure the recovery."""
    original = _strip_docstrings(ast.parse(source))
    original_statements = _statement_dumps(original)
    total = sum(original_statements.values())

    code = compile_source(source, filename=name)
    report = analyze(code)
    reconstructed = render_source(report)
    barriers = tuple(
        f"{item.opname}: {item.reason}" for item in report.expressions.unsupported
    )
    try:
        recovered_tree = _strip_docstrings(ast.parse(reconstructed))
    except SyntaxError:
        return FileMetric(
            name=name,
            original_statements=total,
            recovered_statements=0,
            exact=False,
            parseable=False,
            complete=False,
            barriers=barriers,
        )
    recovered_statements = _statement_dumps(recovered_tree)
    matched = sum((original_statements & recovered_statements).values())
    return FileMetric(
        name=name,
        original_statements=total,
        recovered_statements=matched,
        exact=ast.dump(original) == ast.dump(recovered_tree),
        parseable=True,
        complete=report.expressions.complete,
        barriers=barriers,
    )


def measure_paths(paths: list[Path]) -> CorpusMetric:
    files = []
    for path in paths:
        source = path.read_text(encoding="utf-8", errors="ignore")
        files.append(measure_source(source, name=str(path)))
    return CorpusMetric(files=tuple(files))


def stdlib_corpus_paths() -> list[Path]:
    base = Path(sysconfig.get_paths()["stdlib"])
    return [base / relative for relative in STDLIB_CORPUS]


def measure_stdlib_corpus() -> CorpusMetric:
    base = Path(sysconfig.get_paths()["stdlib"])
    files = []
    for relative in STDLIB_CORPUS:
        source = (base / relative).read_text(encoding="utf-8", errors="ignore")
        files.append(measure_source(source, name=relative))
    return CorpusMetric(files=tuple(files))


def render_metric_markdown(metric: CorpusMetric, *, title: str) -> str:
    lines = [
        f"# {title}",
        "",
        "Method: compile each original module with CPython 3.12, decompile",
        "the bytecode, parse the reconstruction, and compare ASTs with",
        "docstrings removed from both sides. Statement recovery is the",
        "share of original statements whose exact AST appears in the",
        "reconstruction (multiset intersection). A statement recovered in",
        "a normalised equivalent form does not count, so the figure is a",
        "floor. Files whose reconstruction does not parse count as zero.",
        "",
        f"- Files measured: {len(metric.files)}",
        f"- Exact AST recovery: {metric.exact_files} of {len(metric.files)} files",
        f"- Parseable reconstruction: {metric.parseable_files} of "
        f"{len(metric.files)} files",
        f"- Complete without a barrier: {metric.complete_files} of "
        f"{len(metric.files)} files",
        f"- Statement recovery: {metric.recovered_statements} of "
        f"{metric.original_statements} statements "
        f"({metric.recovery:.1%})",
        "",
        "| Module | Statements | Recovered | Recovery | Exact | Parseable | Complete |",
        "| --- | ---: | ---: | ---: | --- | --- | --- |",
    ]
    for item in metric.files:
        lines.append(
            f"| {item.name} | {item.original_statements} | "
            f"{item.recovered_statements} | {item.recovery:.1%} | "
            f"{'yes' if item.exact else 'no'} | "
            f"{'yes' if item.parseable else 'no'} | "
            f"{'yes' if item.complete else 'no'} |"
        )
    histogram = metric.barrier_histogram()
    lines += ["", "## What stopped recovery", ""]
    if histogram:
        for barrier, count in sorted(
            histogram.items(), key=lambda pair: (-pair[1], pair[0])
        ):
            lines.append(f"- {count}x {barrier}")
    else:
        lines.append("- No barriers were hit.")
    lines += [
        "",
        "## Reading the number",
        "",
        "Small algorithmic modules recover almost completely. Large",
        "modules that use constructs outside the current scope, such as",
        "`match` patterns beyond a simple comparison and async iteration,",
        "stop at a barrier and keep only the statements before it, and a",
        "reconstruction that does not parse scores zero even when most of",
        "the module was understood. Normalised forms also score below",
        "their semantic value: an `elif` rebuilt as a nested `if` is",
        "correct code that this metric does not count as recovered.",
        "",
    ]
    return "\n".join(lines)
