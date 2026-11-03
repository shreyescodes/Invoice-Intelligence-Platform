"""Name resolution and type checking.

Runs over the whole syntax tree before anything executes and reports every problem it finds:
unknown names and fields (with a suggestion), operators applied to the wrong kinds of value, enum
comparisons that can never be true (`check.status == "failed"`), missing values used where they
have no meaning, invalid format specs, and actions used in the wrong policy.

It also lays out the runtime frame: each policy's inputs get the first slots, and loop / quantifier
variables are given slots above them with stack discipline, so the compiled code indexes a flat list
instead of looking names up in dictionaries.
"""

from __future__ import annotations

import difflib
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Any

from app.policylang.diagnostics import Diagnostic, Span
from app.policylang.syntax import (
    Binary,
    Call,
    ConstDecl,
    Expr,
    IsNull,
    ListLit,
    Literal,
    Member,
    Module,
    Name,
    Quantifier,
    Rule,
    Template,
    Unary,
)
from app.policylang.types import (
    BOOL,
    DATE,
    DURATION,
    ERROR,
    NUMBER,
    STRING,
    EnumT,
    ListT,
    RecordT,
    Type,
    is_optional,
    is_stringy,
    join,
    optional,
    same_kind,
    strip,
)


@dataclass(frozen=True, slots=True)
class SectionSpec:
    """One kind of policy: the inputs its rules can read and the actions they may take."""

    name: str
    inputs: tuple[tuple[str, Type], ...]
    actions: tuple[str, ...]
    required: bool = False
    description: str = ""
    # Rule names that would clash with something outside the policy (compared case-insensitively).
    reserved_names: frozenset[str] = frozenset()


@dataclass(frozen=True, slots=True)
class _Slot:
    index: int
    ty: Type


@dataclass(frozen=True, slots=True)
class _Const:
    value: Any
    ty: Type


@dataclass(slots=True)
class Scope:
    names: dict[str, _Slot | _Const] = field(default_factory=dict)
    parent: Scope | None = None

    def lookup(self, name: str) -> _Slot | _Const | None:
        scope: Scope | None = self
        while scope is not None:
            if name in scope.names:
                return scope.names[name]
            scope = scope.parent
        return None

    def visible(self) -> list[str]:
        names: list[str] = []
        scope: Scope | None = self
        while scope is not None:
            names += scope.names
            scope = scope.parent
        return names


@dataclass(slots=True)
class CheckedSection:
    spec: SectionSpec
    rules: list[Rule]
    frame_size: int


# Folds a constant expression to its value: (True, value), or (False, None) if it isn't constant.
ConstantFolder = Callable[[Expr, int], tuple[bool, Any]]


def _suggest(name: str, candidates: list[str]) -> str:
    close = difflib.get_close_matches(name, candidates, n=1, cutoff=0.6)
    return f"; did you mean '{close[0]}'?" if close else ""


_ARITHMETIC: dict[tuple[str, Type, Type], Type] = {
    ("+", NUMBER, NUMBER): NUMBER,
    ("-", NUMBER, NUMBER): NUMBER,
    ("*", NUMBER, NUMBER): NUMBER,
    ("/", NUMBER, NUMBER): NUMBER,
    ("+", STRING, STRING): STRING,
    ("+", DATE, DURATION): DATE,
    ("+", DURATION, DATE): DATE,
    ("-", DATE, DURATION): DATE,
    ("-", DATE, DATE): DURATION,
    ("+", DURATION, DURATION): DURATION,
    ("-", DURATION, DURATION): DURATION,
    ("*", NUMBER, DURATION): DURATION,
    ("*", DURATION, NUMBER): DURATION,
}
_ORDERED = (NUMBER, DATE, DURATION)
_FORMAT_SAMPLES: dict[Type, object] = {NUMBER: Decimal("1234.5"), DATE: date(2024, 1, 31), STRING: "text"}


def _is_list(t: Type) -> bool:
    return isinstance(t, ListT)


def _is_text(t: Type) -> bool:
    return is_stringy(t)


# name -> (parameter checks, result type, variadic). Each check is (description, predicate).
_Param = tuple[str, Callable[[Type], bool]]
_NUM: _Param = ("a number", lambda t: t == NUMBER)
_TEXT: _Param = ("text", _is_text)
BUILTINS: dict[str, tuple[tuple[_Param, ...], Type, bool]] = {
    "abs": ((_NUM,), NUMBER, False),
    "round": ((_NUM, _NUM), NUMBER, False),
    "min": ((_NUM, _NUM), NUMBER, True),
    "max": ((_NUM, _NUM), NUMBER, True),
    "len": ((("a list or text", lambda t: _is_list(t) or _is_text(t)),), NUMBER, False),
    "lower": ((_TEXT,), STRING, False),
    "upper": ((_TEXT,), STRING, False),
    "contains": ((_TEXT, _TEXT), BOOL, False),
    "starts_with": ((_TEXT, _TEXT), BOOL, False),
    "days": ((("a duration", lambda t: t == DURATION),), NUMBER, False),
}
QUANTIFIER_NAMES = ("any", "all", "count", "sum")


class Checker:
    def __init__(self, source: str, sections: Mapping[str, SectionSpec], fold: ConstantFolder) -> None:
        self.source = source
        self.sections = sections
        self.fold = fold
        self.diagnostics: list[Diagnostic] = []
        self.all_inputs = {name for spec in sections.values() for name, _ in spec.inputs}
        self.next_slot = 0
        self.max_slot = 0

    def error(self, span: Span, message: str) -> None:
        self.diagnostics.append(Diagnostic(message, span))

    def text(self, node: Expr) -> str:
        return self.source[node.span.start : node.span.end]

    # --- declarations ----------------------------------------------------------------------------

    def check(self, module: Module) -> dict[str, CheckedSection]:
        consts = Scope()
        for decl in module.consts:
            self._const(decl, consts)

        checked: dict[str, CheckedSection] = {}
        rule_names: dict[str, Span] = {}
        for block in module.policies:
            spec = self.sections.get(block.name)
            if spec is None:
                expected = ", ".join(self.sections)
                self.error(
                    block.name_span,
                    f"unknown policy '{block.name}'{_suggest(block.name, list(self.sections))} "
                    f"(policies are: {expected})",
                )
                continue
            if block.name in checked:
                self.error(block.name_span, f"policy '{block.name}' is defined twice; put all its rules in one block")
                continue
            scope = Scope({name: _Slot(i, ty) for i, (name, ty) in enumerate(spec.inputs)}, consts)
            section = CheckedSection(spec, block.rules, len(spec.inputs))
            for rule in block.rules:
                if rule.name in rule_names:
                    self.error(rule.name_span, f"there is already a rule named '{rule.name}'")
                rule_names.setdefault(rule.name, rule.name_span)
                if rule.name.upper() in {n.upper() for n in spec.reserved_names}:
                    self.error(rule.name_span, f"'{rule.name}' is taken by a built-in {spec.name} rule; rename it")
                self.next_slot = self.max_slot = len(spec.inputs)
                self._rule(rule, spec, scope)
                section.frame_size = max(section.frame_size, self.max_slot)
            checked[block.name] = section

        end = Span(len(self.source), len(self.source))
        for spec in self.sections.values():
            if spec.required and spec.name not in checked:
                self.error(end, f"missing 'policy {spec.name}' ({spec.description or 'required'})")
        return checked

    def check_expression(self, node: Expr, inputs: tuple[tuple[str, Type], ...]) -> tuple[Type, int]:
        """Type a standalone expression over the given inputs; returns its type and frame size."""
        scope = Scope({name: _Slot(i, ty) for i, (name, ty) in enumerate(inputs)})
        self.next_slot = self.max_slot = len(inputs)
        return self.expr(node, scope), self.max_slot

    def _const(self, decl: ConstDecl, consts: Scope) -> None:
        if consts.lookup(decl.name) is not None:
            self.error(decl.name_span, f"constant '{decl.name}' is already defined")
            return
        if decl.name in self.all_inputs:
            self.error(decl.name_span, f"'{decl.name}' is a policy input; give the constant another name")
            return
        self.next_slot = self.max_slot = 0
        before = len(self.diagnostics)
        ty = self.expr(decl.value, consts, in_const=True)
        if len(self.diagnostics) > before:
            consts.names[decl.name] = _Const(None, ERROR)
            return
        ok, value = self.fold(decl.value, self.max_slot)
        if not ok:
            self.error(decl.value.span, f"the value of '{decl.name}' must be computable without any invoice data")
            consts.names[decl.name] = _Const(None, ERROR)
            return
        if value is None:
            self.error(decl.value.span, f"'{decl.name}' has no value (it divides by zero or similar)")
            consts.names[decl.name] = _Const(None, ERROR)
            return
        consts.names[decl.name] = _Const(value, strip(ty))

    def _rule(self, rule: Rule, spec: SectionSpec, scope: Scope) -> None:
        if rule.loop_var is not None and rule.collection is not None and rule.loop_span is not None:
            item = self._collection_item(rule.collection, scope, f"'for {rule.loop_var} in ...'")
            scope = self._bind(scope, rule.loop_var, rule.loop_span, item)
            binding = scope.names[rule.loop_var]
            assert isinstance(binding, _Slot)
            rule.loop_slot = binding.index

        cond = self.expr(rule.condition, scope)
        if strip(cond) not in (BOOL, ERROR):
            self.error(rule.condition.span, f"the condition must be true or false, but this is a {cond}")

        if rule.action not in spec.actions:
            allowed = " or ".join(f"'{a}'" for a in spec.actions)
            self.error(rule.action_span, f"'{rule.action}' can't be used in policy {spec.name}; use {allowed}")

        message = self.expr(rule.message, scope)
        if message is not ERROR:
            if is_optional(message) and is_stringy(strip(message)):
                self.error(rule.message.span, "the message may be missing; supply a default with '??'")
            elif not is_stringy(strip(message)):
                self.error(rule.message.span, f"the message must be text, but this is a {message}")

    def _bind(self, scope: Scope, name: str, span: Span, ty: Type) -> Scope:
        if scope.lookup(name) is not None:
            self.error(span, f"'{name}' is already defined here; pick another name")
        slot = self.next_slot
        self.next_slot += 1
        self.max_slot = max(self.max_slot, self.next_slot)
        return Scope({name: _Slot(slot, ty)}, scope)

    def _collection_item(self, node: Expr, scope: Scope, what: str) -> Type:
        return self._item_type(node, self.expr(node, scope), what)

    # --- expressions -----------------------------------------------------------------------------

    def expr(self, node: Expr, scope: Scope, *, in_const: bool = False) -> Type:
        ty = self._expr(node, scope, in_const)
        node.ty = ty
        return ty

    def _expr(self, node: Expr, scope: Scope, in_const: bool) -> Type:
        match node:
            case Literal(value=value):
                if isinstance(value, bool):
                    return BOOL
                if isinstance(value, Decimal):
                    return NUMBER
                if isinstance(value, str):
                    return STRING
                return DURATION
            case Template():
                return self._template(node, scope, in_const)
            case Name():
                return self._name(node, scope, in_const)
            case Member():
                return self._member(node, scope, in_const)
            case Unary():
                return self._unary(node, scope, in_const)
            case Binary():
                return self._binary(node, scope, in_const)
            case IsNull(operand=operand):
                ty = self.expr(operand, scope, in_const=in_const)
                if ty is not ERROR and not is_optional(ty):
                    self.error(node.span, f"'{self.text(operand)}' is never missing, so this test is always the same")
                return BOOL
            case ListLit():
                return self._list(node, scope, in_const)
            case Call():
                return self._call(node, scope, in_const)
            case Quantifier():
                return self._quantifier(node, scope, in_const)
        raise TypeError(f"unexpected node {node!r}")  # pragma: no cover

    def _template(self, node: Template, scope: Scope, in_const: bool) -> Type:
        for part in node.parts:
            if isinstance(part, str):
                continue
            ty = self.expr(part.expr, scope, in_const=in_const)
            base = strip(ty)
            if isinstance(base, (ListT, RecordT)):
                self.error(part.expr.span, f"a {base} can't be put into a message; pick one of its fields")
                continue
            if part.spec is None or base is ERROR:
                continue
            sample = _FORMAT_SAMPLES.get(STRING if is_stringy(base) else base)
            if sample is None:
                self.error(part.span, f"format specs apply to numbers, dates and text, not to a {base}")
                continue
            try:
                format(sample, part.spec)
            except (ValueError, TypeError):
                self.error(part.span, f"'{part.spec}' is not a valid format for {base}")
        return STRING

    def _name(self, node: Name, scope: Scope, in_const: bool) -> Type:
        binding = scope.lookup(node.name)
        if binding is None:
            if in_const and node.name in self.all_inputs:
                self.error(
                    node.span,
                    f"constants are computed once, before any invoice is seen, so they can't use '{node.name}'",
                )
            else:
                self.error(node.span, f"unknown name '{node.name}'{_suggest(node.name, scope.visible())}")
            return ERROR
        if isinstance(binding, _Const):
            node.constant = binding.value
            return binding.ty
        node.slot = binding.index
        return binding.ty

    def _member(self, node: Member, scope: Scope, in_const: bool) -> Type:
        obj = self.expr(node.obj, scope, in_const=in_const)
        base = strip(obj)
        if base is ERROR:
            return ERROR
        if not isinstance(base, RecordT):
            self.error(node.name_span, f"'{self.text(node.obj)}' is a {obj}; it has no field '{node.name}'")
            return ERROR
        ty = base.field(node.name)
        if ty is None:
            fields = base.field_names()
            self.error(
                node.name_span,
                f"{base.name} has no field '{node.name}'{_suggest(node.name, fields)} (fields: {', '.join(fields)})",
            )
            return ERROR
        return optional(ty, is_optional(obj))

    def _unary(self, node: Unary, scope: Scope, in_const: bool) -> Type:
        ty = self.expr(node.operand, scope, in_const=in_const)
        base = strip(ty)
        want = (BOOL,) if node.op == "not" else (NUMBER, DURATION)
        if base is not ERROR and base not in want:
            self.error(node.span, f"'{node.op}' needs {' or '.join(map(str, want))}, but this is a {ty}")
            return ERROR
        return ty

    def _binary(self, node: Binary, scope: Scope, in_const: bool) -> Type:
        op = node.op
        left = self.expr(node.left, scope, in_const=in_const)
        right = self.expr(node.right, scope, in_const=in_const)
        lb, rb = strip(left), strip(right)
        maybe_missing = is_optional(left) or is_optional(right)
        if lb is ERROR or rb is ERROR:
            return BOOL if op in ("and", "or", "==", "!=", "<", "<=", ">", ">=", "in", "not in") else ERROR

        if op in ("and", "or"):
            for side, ty in ((node.left, left), (node.right, right)):
                if strip(ty) != BOOL:
                    self.error(side.span, f"'{op}' needs true/false on both sides, but this is a {ty}")
            return optional(BOOL, maybe_missing)

        if op == "??":
            if not is_optional(left):
                self.error(node.op_span, f"'{self.text(node.left)}' is never missing, so '??' has no effect")
                return left
            if not same_kind(lb, rb):
                self.error(node.right.span, f"the default must be a {lb}, but this is a {right}")
                return ERROR
            return optional(join(lb, rb), is_optional(right))

        if op in ("==", "!="):
            if not same_kind(lb, rb) or isinstance(lb, RecordT) or isinstance(rb, RecordT):
                self.error(node.op_span, f"can't compare {left} with {right}")
            else:
                self._check_enum(lb, node.left, node.right)
                self._check_enum(rb, node.right, node.left)
            return optional(BOOL, maybe_missing)

        if op in ("<", "<=", ">", ">="):
            if lb != rb or lb not in _ORDERED:
                self.error(node.op_span, f"'{op}' compares numbers, dates or durations, not {left} and {right}")
            return optional(BOOL, maybe_missing)

        if op in ("in", "not in"):
            if not isinstance(rb, ListT):
                self.error(node.right.span, f"'{op}' needs a list on the right, but this is a {right}")
            elif not same_kind(lb, rb.item):
                self.error(node.op_span, f"a {left} can never be in a {rb}")
            elif isinstance(node.right, ListLit):
                for item in node.right.items:
                    self._check_enum(lb, node.left, item)
            return optional(BOOL, maybe_missing)

        key = (op, STRING if is_stringy(lb) else lb, STRING if is_stringy(rb) else rb)
        result = _ARITHMETIC.get(key)
        if result is None:
            self.error(node.op_span, f"can't apply '{op}' to {left} and {right}")
            return ERROR
        return optional(result, maybe_missing)

    def _check_enum(self, ty: Type, enum_side: Expr, other: Expr) -> None:
        if not isinstance(ty, EnumT):
            return
        value: object = None
        if isinstance(other, Literal):
            value = other.value
        elif isinstance(other, Name):
            value = other.constant
        if isinstance(value, str) and value not in ty.values:
            choices = ", ".join(f'"{v}"' for v in ty.values)
            self.error(
                other.span,
                f'"{value}" is never a value of {self.text(enum_side)}{_suggest(value, list(ty.values))} '
                f"(it is one of {choices})",
            )

    def _list(self, node: ListLit, scope: Scope, in_const: bool) -> Type:
        if not node.items:
            self.error(node.span, "empty lists aren't allowed")
            return ERROR
        item_ty: Type = ERROR
        for item in node.items:
            ty = self.expr(item, scope, in_const=in_const)
            if ty is ERROR:
                continue
            if is_optional(ty):
                self.error(item.span, "list items can't be missing values")
            elif isinstance(ty, (ListT, RecordT)):
                self.error(item.span, f"a {ty} can't be a list item")
            elif item_ty is not ERROR and not same_kind(item_ty, ty):
                self.error(item.span, f"this list mixes {item_ty} and {ty}")
            else:
                item_ty = join(item_ty, ty)
        return ListT(item_ty) if item_ty is not ERROR else ERROR

    def _call(self, node: Call, scope: Scope, in_const: bool) -> Type:
        types = [self.expr(arg, scope, in_const=in_const) for arg in node.args]
        if node.func in QUANTIFIER_NAMES:
            self.error(node.span, f"write {node.func}(item in list: ...)")
            return ERROR
        signature = BUILTINS.get(node.func)
        if signature is None:
            names = sorted([*BUILTINS, *QUANTIFIER_NAMES])
            self.error(node.func_span, f"unknown function '{node.func}'{_suggest(node.func, names)}")
            return ERROR
        params, result, variadic = signature
        arity_ok = len(types) >= len(params) if variadic else len(types) == len(params)
        if node.func == "round" and len(types) == 1:
            arity_ok = True
        if not arity_ok:
            count = f"at least {len(params)}" if variadic else str(len(params))
            self.error(node.span, f"{node.func}() takes {count} argument(s), got {len(types)}")
            return ERROR
        ok = True
        for i, (arg, ty) in enumerate(zip(node.args, types, strict=True)):
            desc, accepts = params[min(i, len(params) - 1)]
            base = strip(ty)
            if base is not ERROR and not accepts(base):
                self.error(arg.span, f"{node.func}() needs {desc} here, but this is a {ty}")
                ok = False
        if not ok or any(strip(t) is ERROR for t in types):
            return ERROR
        return optional(result, any(is_optional(t) for t in types))

    def _quantifier(self, node: Quantifier, scope: Scope, in_const: bool) -> Type:
        collection = self.expr(node.collection, scope, in_const=in_const)
        item = self._item_type(node.collection, collection, f"{node.kind}(...)")
        saved = self.next_slot
        inner = self._bind(scope, node.var, node.var_span, item)
        binding = inner.names[node.var]
        assert isinstance(binding, _Slot)
        node.slot = binding.index
        body = self.expr(node.body, inner, in_const=in_const)
        self.next_slot = saved
        want = NUMBER if node.kind == "sum" else BOOL
        if strip(body) not in (want, ERROR):
            what = "a number" if want == NUMBER else "true or false"
            self.error(node.body.span, f"{node.kind}(...) needs {what} after ':', but this is a {body}")
        result = NUMBER if node.kind in ("count", "sum") else BOOL
        body_missing = node.kind in ("any", "all") and is_optional(body)
        return optional(result, is_optional(collection) or body_missing)

    def _item_type(self, node: Expr, ty: Type, what: str) -> Type:
        base = strip(ty)
        if base is ERROR:
            return ERROR
        if not isinstance(base, ListT):
            self.error(node.span, f"{what} needs a list, but '{self.text(node)}' is a {ty}")
            return ERROR
        return base.item
