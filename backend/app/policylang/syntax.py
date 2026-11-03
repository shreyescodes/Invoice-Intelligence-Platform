"""Syntax tree. The parser builds it; the checker fills in `ty` and resolves names to frame slots."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import timedelta
from decimal import Decimal
from typing import Any

from app.policylang.diagnostics import Span
from app.policylang.types import ERROR, Type

LiteralValue = Decimal | str | bool | timedelta


@dataclass(eq=False, kw_only=True)
class Expr:
    span: Span
    ty: Type = field(default=ERROR, init=False)


@dataclass(eq=False, kw_only=True)
class Literal(Expr):
    value: LiteralValue


@dataclass(eq=False, kw_only=True)
class Interpolation:
    expr: Expr
    spec: str | None
    span: Span


@dataclass(eq=False, kw_only=True)
class Template(Expr):
    """A string with `{expression}` or `{expression:format}` holes."""

    parts: list[str | Interpolation]


@dataclass(eq=False, kw_only=True)
class Name(Expr):
    name: str
    # Resolved by the checker: a frame slot for inputs and loop variables, or a folded constant.
    slot: int | None = field(default=None, init=False)
    constant: Any = field(default=None, init=False)


@dataclass(eq=False, kw_only=True)
class Member(Expr):
    obj: Expr
    name: str
    name_span: Span


@dataclass(eq=False, kw_only=True)
class Unary(Expr):
    op: str  # "not" | "-"
    operand: Expr


@dataclass(eq=False, kw_only=True)
class Binary(Expr):
    op: str  # arithmetic, comparison, "and", "or", "??", "in", "not in"
    left: Expr
    right: Expr
    op_span: Span


@dataclass(eq=False, kw_only=True)
class IsNull(Expr):
    operand: Expr
    negated: bool


@dataclass(eq=False, kw_only=True)
class ListLit(Expr):
    items: list[Expr]


@dataclass(eq=False, kw_only=True)
class Call(Expr):
    func: str
    func_span: Span
    args: list[Expr]


@dataclass(eq=False, kw_only=True)
class Quantifier(Expr):
    """`any(x in xs: cond)`, `all(...)`, `count(...)` and `sum(x in xs: amount)`."""

    kind: str
    var: str
    var_span: Span
    collection: Expr
    body: Expr
    slot: int = field(default=-1, init=False)


@dataclass(eq=False, kw_only=True)
class ConstDecl:
    name: str
    name_span: Span
    value: Expr


@dataclass(eq=False, kw_only=True)
class Rule:
    name: str
    name_span: Span
    loop_var: str | None
    loop_span: Span | None
    collection: Expr | None
    condition: Expr
    action: str
    action_span: Span
    message: Expr
    loop_slot: int = field(default=-1, init=False)


@dataclass(eq=False, kw_only=True)
class PolicyBlock:
    name: str
    name_span: Span
    rules: list[Rule]


@dataclass(eq=False, kw_only=True)
class Module:
    consts: list[ConstDecl]
    policies: list[PolicyBlock]
