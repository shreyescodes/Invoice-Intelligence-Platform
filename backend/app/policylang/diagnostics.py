"""Source positions and compiler errors, rendered with the offending line and a caret underline."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class Span:
    """Half-open range of character offsets into the policy source."""

    start: int
    end: int

    def to(self, other: Span) -> Span:
        return Span(self.start, max(self.end, other.end))


@dataclass(frozen=True, slots=True)
class Diagnostic:
    message: str
    span: Span


class SyntaxProblem(Exception):
    """Raised by the lexer and parser; the parser turns it into a Diagnostic and resynchronises."""

    def __init__(self, message: str, span: Span) -> None:
        super().__init__(message)
        self.diagnostic = Diagnostic(message, span)


def line_col(source: str, offset: int) -> tuple[int, int]:
    """1-based line and column of a character offset."""
    offset = max(0, min(offset, len(source)))
    line = source.count("\n", 0, offset) + 1
    line_start = source.rfind("\n", 0, offset) + 1
    return line, offset - line_start + 1


def render(source: str, filename: str, diagnostic: Diagnostic) -> str:
    line, col = line_col(source, diagnostic.span.start)
    line_start = source.rfind("\n", 0, diagnostic.span.start) + 1
    line_end = source.find("\n", line_start)
    if line_end == -1:
        line_end = len(source)
    text = source[line_start:line_end]
    width = max(1, min(diagnostic.span.end, line_end) - diagnostic.span.start)
    gutter = f"{line:>5} | "
    return (
        f"{filename}:{line}:{col}: error: {diagnostic.message}\n"
        f"{gutter}{text}\n"
        f"{' ' * (len(gutter) - 2)}| {' ' * (col - 1)}{'^' * width}"
    )


class PolicyError(Exception):
    """A policy file did not compile. `str()` lists every problem found, with source context."""

    def __init__(self, diagnostics: list[Diagnostic], source: str, filename: str) -> None:
        self.diagnostics = sorted(diagnostics, key=lambda d: d.span.start)
        self.source = source
        self.filename = filename
        super().__init__(self.render())

    def render(self) -> str:
        count = len(self.diagnostics)
        header = f"{count} error{'s' if count != 1 else ''} in {self.filename}"
        return "\n\n".join([header, *(render(self.source, self.filename, d) for d in self.diagnostics)])
