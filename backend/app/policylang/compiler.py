"""Compiles a checked syntax tree into Python closures.

Each expression becomes a function of the frame (a flat list of slot values laid out by the
checker), so evaluation does no name lookups and no dispatch on node types. Alongside each function
the compiler tracks which frame slots the expression reads; an expression that reads none is
constant, and is evaluated once here and replaced by its value (constant folding).

Runtime semantics:

* Numbers are `Decimal`; there is no float arithmetic anywhere.
* A missing value is `None` and propagates like SQL NULL: `missing > 5` is missing, and a rule only
  fires when its condition is exactly true. `and` / `or` use three-valued (Kleene) logic, so
  `false and missing` is false and `true or missing` is true.
* Operations that have no answer - division by zero, an out-of-range date - produce a missing value
  instead of raising. Together with the checker this means a compiled policy cannot fail at runtime.
"""

from __future__ import annotations

import decimal
import operator
from collections.abc import Callable, Sequence
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from app.policylang.syntax import (
    Binary,
    Call,
    Expr,
    IsNull,
    ListLit,
    Literal,
    Member,
    Name,
    Quantifier,
    Template,
    Unary,
)

Frame = list[Any]
Fn = Callable[[Frame], Any]
Code = tuple[Fn, frozenset[int]]  # the function, and the frame slots it reads

_NO_SLOTS: frozenset[int] = frozenset()
_ARITH_ERRORS = (decimal.InvalidOperation, decimal.DivisionByZero, decimal.Overflow, OverflowError, ArithmeticError)


def _const(value: Any) -> Code:
    return (lambda _frame: value), _NO_SLOTS


def render_value(value: Any, spec: str | None = None) -> str:
    """How a value appears inside a message."""
    if value is None:
        return "n/a"
    if spec:
        try:
            # Messages are read by people, so 0.665 shows as 0.67 (half-up), not 0.66 (banker's rounding).
            with decimal.localcontext(rounding=decimal.ROUND_HALF_UP):
                return format(value, spec)
        except (ValueError, TypeError):
            pass  # the checker validated the spec; fall back rather than fail a rule
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, timedelta):
        return f"{value.days} day{'s' if abs(value.days) != 1 else ''}"
    if isinstance(value, date):
        return value.isoformat()
    return str(value)


def _arith(op: str) -> Callable[[Any, Any], Any]:
    fn: Callable[[Any, Any], Any] = {
        "+": operator.add,
        "-": operator.sub,
        "*": operator.mul,
        "/": operator.truediv,
    }[op]

    def apply(a: Any, b: Any) -> Any:
        if a is None or b is None:
            return None
        if op == "/" and not b:
            return None
        try:
            if isinstance(b, timedelta) and isinstance(a, Decimal):
                a, b = b, a
            if isinstance(a, timedelta) and isinstance(b, Decimal):
                # Durations are whole days: `n * 1 day` with a fractional n has no answer.
                return a * int(b) if b == b.to_integral_value() else None
            return fn(a, b)
        except _ARITH_ERRORS:
            return None

    return apply


_COMPARE: dict[str, Callable[[Any, Any], bool]] = {
    "==": operator.eq,
    "!=": operator.ne,
    "<": operator.lt,
    "<=": operator.le,
    ">": operator.gt,
    ">=": operator.ge,
}


def _round(value: Decimal, places: Decimal | None = None) -> Decimal | None:
    digits = Decimal(0) if places is None else places
    if digits != digits.to_integral_value() or not -12 <= digits <= 12:
        return None
    try:
        return value.quantize(Decimal(1).scaleb(-int(digits)), rounding=decimal.ROUND_HALF_UP)
    except _ARITH_ERRORS:
        return None


def _len(value: Sequence[Any] | str) -> Decimal:
    return Decimal(len(value))


_BUILTINS: dict[str, Callable[..., Any]] = {
    "abs": abs,
    "round": _round,
    "min": min,
    "max": max,
    "len": _len,
    "lower": str.lower,
    "upper": str.upper,
    "contains": lambda text, part: part.lower() in text.lower(),
    "starts_with": lambda text, prefix: text.lower().startswith(prefix.lower()),
    "days": lambda d: Decimal(d.days),
}


class Compiler:
    def __init__(self, frame_size: int) -> None:
        self.frame_size = frame_size

    def compile(self, node: Expr) -> Code:
        fn, reads = self._compile(node)
        if reads or isinstance(node, Literal):
            return fn, reads
        # Constant: evaluate now. The scratch frame only holds the expression's own loop variables.
        return _const(fn([None] * self.frame_size))

    def _compile(self, node: Expr) -> Code:
        match node:
            case Literal(value=value):
                return _const(value)
            case Name(slot=slot, constant=constant):
                if slot is None:
                    return _const(constant)
                return (lambda frame: frame[slot]), frozenset({slot})
            case Member(obj=obj, name=name):
                get, reads = self.compile(obj)
                return (lambda frame: None if (o := get(frame)) is None else o[name]), reads
            case Unary(op="not", operand=operand):
                get, reads = self.compile(operand)
                return (lambda frame: None if (v := get(frame)) is None else not v), reads
            case Unary(op="-", operand=operand):
                get, reads = self.compile(operand)
                return (lambda frame: None if (v := get(frame)) is None else -v), reads
            case Binary():
                return self._binary(node)
            case IsNull(operand=operand, negated=negated):
                get, reads = self.compile(operand)
                if negated:
                    return (lambda frame: get(frame) is not None), reads
                return (lambda frame: get(frame) is None), reads
            case ListLit(items=items):
                codes = [self.compile(i) for i in items]
                getters = [c[0] for c in codes]
                return (lambda frame: [g(frame) for g in getters]), frozenset().union(*(c[1] for c in codes))
            case Call():
                return self._call(node)
            case Quantifier():
                return self._quantifier(node)
            case Template():
                return self._template(node)
        raise TypeError(f"unexpected node {node!r}")  # pragma: no cover

    def _binary(self, node: Binary) -> Code:
        left, lreads = self.compile(node.left)
        right, rreads = self.compile(node.right)
        reads = lreads | rreads
        op = node.op

        if op == "and":

            def and_(frame: Frame) -> bool | None:
                a = left(frame)
                if a is False:
                    return False
                b = right(frame)
                if b is False:
                    return False
                return None if a is None or b is None else True

            return and_, reads

        if op == "or":

            def or_(frame: Frame) -> bool | None:
                a = left(frame)
                if a is True:
                    return True
                b = right(frame)
                if b is True:
                    return True
                return None if a is None or b is None else False

            return or_, reads

        if op == "??":
            return (lambda frame: v if (v := left(frame)) is not None else right(frame)), reads

        if op in _COMPARE:
            compare = _COMPARE[op]

            def cmp(frame: Frame) -> bool | None:
                a, b = left(frame), right(frame)
                return None if a is None or b is None else compare(a, b)

            return cmp, reads

        if op in ("in", "not in"):
            negate = op == "not in"

            def member(frame: Frame) -> bool | None:
                a, items = left(frame), right(frame)
                if a is None or items is None:
                    return None
                return (a in items) != negate

            return member, reads

        apply = _arith(op)
        return (lambda frame: apply(left(frame), right(frame))), reads

    def _call(self, node: Call) -> Code:
        codes = [self.compile(arg) for arg in node.args]
        getters = [c[0] for c in codes]
        impl = _BUILTINS[node.func]

        def call(frame: Frame) -> Any:
            args = [g(frame) for g in getters]
            if any(a is None for a in args):
                return None
            try:
                return impl(*args)
            except _ARITH_ERRORS:
                return None

        return call, frozenset().union(*(c[1] for c in codes))

    def _quantifier(self, node: Quantifier) -> Code:
        items_of, creads = self.compile(node.collection)
        body, breads = self.compile(node.body)
        slot, kind = node.slot, node.kind
        reads = creads | (breads - {slot})

        def run(frame: Frame) -> Any:
            items = items_of(frame)
            if items is None:
                return None
            if kind == "count":
                total = 0
                for item in items:
                    frame[slot] = item
                    total += body(frame) is True
                return Decimal(total)
            if kind == "sum":
                acc = Decimal(0)
                for item in items:
                    frame[slot] = item
                    value = body(frame)
                    if value is not None:  # like SQL SUM, missing values are skipped
                        acc += value
                return acc
            # any / all with three-valued logic
            decisive = kind == "any"  # the value that settles the answer
            unknown = False
            for item in items:
                frame[slot] = item
                value = body(frame)
                if value is decisive:
                    return decisive
                unknown = unknown or value is None
            return None if unknown else not decisive

        return run, reads

    def _template(self, node: Template) -> Code:
        pieces: list[Fn] = []
        reads: frozenset[int] = _NO_SLOTS
        for part in node.parts:
            if isinstance(part, str):
                pieces.append(_const(part)[0])
            else:
                get, part_reads = self.compile(part.expr)
                reads |= part_reads
                pieces.append(_hole(get, part.spec))
        return (lambda frame: "".join(piece(frame) for piece in pieces)), reads


def _hole(get: Fn, spec: str | None) -> Fn:
    return lambda frame: render_value(get(frame), spec)


def fold_constant(node: Expr, frame_size: int) -> tuple[bool, Any]:
    """Evaluate a checked expression at compile time, if it doesn't depend on any input."""
    compiler = Compiler(frame_size)
    fn, reads = compiler.compile(node)
    if reads:
        return False, None
    return True, fn([])
