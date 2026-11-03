"""Tokenizer.

Tokens are produced on demand rather than all at once, so that the parser can lex the expression
inside a message template's `{...}` and stop at the closing brace without knowing in advance where
the expression ends.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum

from app.policylang.diagnostics import Span, SyntaxProblem

KEYWORDS = frozenset(
    {
        "policy",
        "rule",
        "const",
        "for",
        "in",
        "when",
        "and",
        "or",
        "not",
        "is",
        "null",
        "true",
        "false",
        "review",
        "deny",
        "warn",
        "fail",
    }
)

# Longest first, so "??" wins over "?" and "<=" over "<".
_OPERATORS = ("??", "==", "!=", "<=", ">=", *"<>+-*/()[],.:={}")


class Kind(StrEnum):
    NUMBER = "number"
    STRING = "string"
    IDENT = "name"
    KEYWORD = "keyword"
    OP = "symbol"
    EOF = "end of file"


@dataclass(frozen=True, slots=True)
class Token:
    kind: Kind
    text: str  # source text; for strings, the raw text between the quotes
    span: Span
    number: Decimal | None = None

    def is_(self, kind: Kind, text: str | None = None) -> bool:
        return self.kind is kind and (text is None or self.text == text)

    def describe(self) -> str:
        if self.kind is Kind.EOF:
            return "the end of the file"
        if self.kind is Kind.STRING:
            return "a string"
        return f"'{self.text}'"


def _is_ident_start(ch: str) -> bool:
    return ch.isascii() and (ch.isalpha() or ch == "_")


def _is_ident_char(ch: str) -> bool:
    return ch.isascii() and (ch.isalnum() or ch == "_")


class Lexer:
    def __init__(self, source: str, start: int = 0, end: int | None = None) -> None:
        self.source = source
        self.pos = start
        self.end = len(source) if end is None else end

    def _skip_trivia(self) -> None:
        src, end = self.source, self.end
        while self.pos < end:
            ch = src[self.pos]
            if ch in " \t\r\n":
                self.pos += 1
            elif ch == "#":
                newline = src.find("\n", self.pos, end)
                self.pos = end if newline == -1 else newline
            else:
                return

    def next(self) -> Token:
        self._skip_trivia()
        src, start = self.source, self.pos
        if start >= self.end:
            return Token(Kind.EOF, "", Span(self.end, self.end))
        ch = src[start]

        if ch.isdigit():
            return self._number(start)
        if _is_ident_start(ch):
            pos = start + 1
            while pos < self.end and _is_ident_char(src[pos]):
                pos += 1
            self.pos = pos
            text = src[start:pos]
            return Token(Kind.KEYWORD if text in KEYWORDS else Kind.IDENT, text, Span(start, pos))
        if ch in "\"'":
            return self._string(start, ch)
        for op in _OPERATORS:
            if src.startswith(op, start) and start + len(op) <= self.end:
                self.pos = start + len(op)
                return Token(Kind.OP, op, Span(start, self.pos))

        self.pos = start + 1  # step past it so the parser can resynchronise
        hint = " (use 'and', 'or' and 'not')" if ch in "&|!" else ""
        raise SyntaxProblem(f"unexpected character {ch!r}{hint}", Span(start, start + 1))

    def _number(self, start: int) -> Token:
        src, pos = self.source, start
        while pos < self.end and (src[pos].isdigit() or src[pos] == "_"):
            pos += 1
        if pos + 1 < self.end and src[pos] == "." and src[pos + 1].isdigit():
            pos += 1
            while pos < self.end and (src[pos].isdigit() or src[pos] == "_"):
                pos += 1
        text = src[start:pos]
        if pos < self.end and _is_ident_char(src[pos]):
            self.pos = pos + 1
            raise SyntaxProblem(f"malformed number '{text}{src[pos]}'", Span(start, pos + 1))
        self.pos = pos
        if text.endswith("_") or "__" in text or "_." in text:
            raise SyntaxProblem(f"malformed number '{text}'", Span(start, pos))
        return Token(Kind.NUMBER, text, Span(start, pos), Decimal(text.replace("_", "")))

    def _string(self, start: int, quote: str) -> Token:
        src, pos = self.source, start + 1
        while pos < self.end:
            ch = src[pos]
            if ch == "\\":
                pos += 2
                continue
            if ch == quote:
                self.pos = pos + 1
                return Token(Kind.STRING, src[start + 1 : pos], Span(start, pos + 1))
            if ch == "\n":
                break
            pos += 1
        self.pos = min(pos, self.end)
        raise SyntaxProblem("unterminated string", Span(start, self.pos))
