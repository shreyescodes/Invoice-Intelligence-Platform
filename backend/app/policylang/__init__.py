"""A small, statically typed rule language for accounts-payable policy.

    policy routing

    rule above_auto_approval_limit
      when invoice.total > config.auto_approve_limit
      review "Amount exceeds the auto-approval limit of {config.auto_approve_limit:,.0f}"

Source goes through four stages: `lexer` -> `parser` (syntax tree) -> `checker` (names resolved to
frame slots, every expression typed) -> `compiler` (closures, constants folded). Nothing runs until
the whole file has compiled cleanly, and inputs are validated against the declared schema on the way
in, so a compiled policy cannot raise while it evaluates an invoice.

The language knows nothing about invoices: the caller declares the policy sections, their inputs
and their allowed actions as `SectionSpec`s. See docs/policy-language.md for the reference.
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from enum import Enum
from typing import Any

from app.policylang.checker import CheckedSection, Checker, SectionSpec
from app.policylang.compiler import Compiler, Fn, fold_constant
from app.policylang.diagnostics import Diagnostic, PolicyError, SyntaxProblem
from app.policylang.lexer import Kind
from app.policylang.parser import Parser, parse
from app.policylang.types import (
    BOOL,
    DATE,
    DURATION,
    NUMBER,
    STRING,
    EnumT,
    ListT,
    Opt,
    RecordT,
    Type,
)

__all__ = [
    "BOOL",
    "DATE",
    "DURATION",
    "NUMBER",
    "STRING",
    "EnumT",
    "Expression",
    "Firing",
    "InputError",
    "ListT",
    "Opt",
    "Policy",
    "PolicyError",
    "RecordT",
    "SectionSpec",
    "compile_expression",
    "compile_policy",
]


class InputError(TypeError):
    """The caller passed a value that doesn't match the declared input schema (a programming error)."""


@dataclass(frozen=True, slots=True)
class Firing:
    """A rule whose condition held: its name, its action and the rendered message."""

    rule: str
    action: str
    message: str


@dataclass(frozen=True, slots=True)
class _Rule:
    name: str
    action: str
    loop: Fn | None
    loop_slot: int
    condition: Fn
    message: Fn


@dataclass(frozen=True, slots=True)
class _Section:
    spec: SectionSpec
    frame_size: int
    rules: tuple[_Rule, ...]


class Policy:
    def __init__(self, filename: str, source: str, specs: Mapping[str, SectionSpec], sections: dict[str, _Section]):
        self.filename = filename
        self.version = hashlib.sha256(source.encode("utf-8")).hexdigest()[:12]
        self._specs = dict(specs)
        self._sections = sections

    def rule_names(self, section: str) -> list[str]:
        compiled = self._sections.get(section)
        return [r.name for r in compiled.rules] if compiled else []

    def run(self, section: str, inputs: Mapping[str, Any]) -> list[Firing]:
        """Evaluate every rule of a section, in file order, and return the ones that fired."""
        spec = self._specs[section]
        compiled = self._sections.get(section)
        if compiled is None:
            return []
        frame: list[Any] = [None] * compiled.frame_size
        for index, (name, ty) in enumerate(spec.inputs):
            if name not in inputs:
                raise InputError(f"policy {section} needs input '{name}'")
            frame[index] = coerce(inputs[name], ty, name)

        fired: list[Firing] = []
        for rule in compiled.rules:
            if rule.loop is None:
                if rule.condition(frame) is True:
                    fired.append(Firing(rule.name, rule.action, rule.message(frame)))
                continue
            for item in rule.loop(frame) or ():
                frame[rule.loop_slot] = item
                if rule.condition(frame) is True:
                    fired.append(Firing(rule.name, rule.action, rule.message(frame)))
        return fired


class Expression:
    """A single compiled expression, for tests and tooling."""

    def __init__(self, ty: Type, fn: Fn, inputs: tuple[tuple[str, Type], ...], frame_size: int) -> None:
        self.type = ty
        self._fn = fn
        self._inputs = inputs
        self._frame_size = frame_size

    def __call__(self, values: Mapping[str, Any] | None = None) -> Any:
        values = values or {}
        frame: list[Any] = [None] * self._frame_size
        for index, (name, ty) in enumerate(self._inputs):
            frame[index] = coerce(values.get(name), ty, name)
        return self._fn(frame)


def compile_expression(
    source: str, inputs: Sequence[tuple[str, Type]] = (), filename: str = "<expression>"
) -> Expression:
    declared = tuple(inputs)
    parser = Parser(source)
    diagnostics = parser.diagnostics
    try:
        node = parser.expression()
        if parser.tok.kind is not Kind.EOF:
            raise SyntaxProblem(f"unexpected {parser.tok.describe()} after the expression", parser.tok.span)
    except SyntaxProblem as problem:
        raise PolicyError([*diagnostics, problem.diagnostic], source, filename) from None
    checker = Checker(source, {}, fold_constant)
    ty, frame_size = checker.check_expression(node, declared)
    diagnostics += checker.diagnostics
    if diagnostics:
        raise PolicyError(diagnostics, source, filename)
    fn, _ = Compiler(frame_size).compile(node)
    return Expression(ty, fn, declared, frame_size)


def coerce(value: Any, ty: Type, path: str) -> Any:
    """Convert a Python value to its runtime representation, checking it against the declared type."""
    if isinstance(ty, Opt):
        return None if value is None else coerce(value, ty.inner, path)
    if value is None:
        raise InputError(f"{path} is missing, but it is declared as always present")
    if isinstance(value, Enum):
        value = value.value
    if ty == NUMBER:
        if isinstance(value, bool) or not isinstance(value, (Decimal, int, float)):
            raise InputError(f"{path} should be a number, got {type(value).__name__}")
        number = value if isinstance(value, Decimal) else Decimal(str(value))
        if not number.is_finite():
            raise InputError(f"{path} is not a finite number")
        return number
    if ty == STRING or isinstance(ty, EnumT):
        if not isinstance(value, str):
            raise InputError(f"{path} should be text, got {type(value).__name__}")
        if isinstance(ty, EnumT) and value not in ty.values:
            raise InputError(f"{path} is {value!r}, which is not one of {ty.values}")
        return value
    if ty == BOOL and isinstance(value, bool):
        return value
    if ty == DATE and isinstance(value, date) and not isinstance(value, datetime):
        return value
    if ty == DURATION and isinstance(value, timedelta):
        return value
    if isinstance(ty, ListT) and isinstance(value, (list, tuple)):
        return [coerce(item, ty.item, f"{path}[{i}]") for i, item in enumerate(value)]
    if isinstance(ty, RecordT) and isinstance(value, Mapping):
        record: dict[str, Any] = {}
        for name, field_ty in ty.fields:
            if name not in value:
                raise InputError(f"{path} has no '{name}'")
            record[name] = coerce(value[name], field_ty, f"{path}.{name}")
        return record
    raise InputError(f"{path} should be a {ty}, got {type(value).__name__}")


def compile_policy(source: str, sections: Sequence[SectionSpec], filename: str = "<policy>") -> Policy:
    """Parse, check and compile a policy file. Raises PolicyError listing every problem found."""
    specs = {spec.name: spec for spec in sections}
    module, diagnostics = parse(source)
    checker = Checker(source, specs, fold_constant)
    checked = checker.check(module)
    diagnostics += checker.diagnostics

    compiled: dict[str, _Section] = {}
    if not diagnostics:
        for name, section in checked.items():
            compiled[name] = _compile_section(section, diagnostics)
    if diagnostics:
        raise PolicyError(diagnostics, source, filename)
    return Policy(filename, source, specs, compiled)


def _compile_section(section: CheckedSection, diagnostics: list[Diagnostic]) -> _Section:
    compiler = Compiler(section.frame_size)
    rules: list[_Rule] = []
    for rule in section.rules:
        loop = compiler.compile(rule.collection)[0] if rule.collection is not None else None
        condition, reads = compiler.compile(rule.condition)
        if not reads:
            always = condition([None] * section.frame_size)
            state = "true" if always is True else "false" if always is False else "missing"
            diagnostics.append(
                Diagnostic(f"this condition doesn't depend on the invoice: it is always {state}", rule.condition.span)
            )
        rules.append(
            _Rule(
                name=rule.name,
                action=rule.action,
                loop=loop,
                loop_slot=rule.loop_slot,
                condition=condition,
                message=compiler.compile(rule.message)[0],
            )
        )
    return _Section(section.spec, section.frame_size, tuple(rules))
