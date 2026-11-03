"""Static types.

Every expression has a type before anything runs. `Opt(T)` marks a value that may be missing (an
invoice without a total, an invoice whose vendor is not in the master); the checker makes sure such
values are only used where a missing value has a defined meaning.
"""

from __future__ import annotations

from dataclasses import dataclass


class Type:
    __slots__ = ()


@dataclass(frozen=True, slots=True)
class Prim(Type):
    name: str

    def __str__(self) -> str:
        return self.name


NUMBER = Prim("number")
STRING = Prim("string")
BOOL = Prim("boolean")
DATE = Prim("date")
DURATION = Prim("duration")
# Given to an expression that already produced an error, so one mistake doesn't cascade into many.
ERROR = Prim("<error>")


@dataclass(frozen=True, slots=True)
class EnumT(Type):
    """A string that can only take one of a fixed set of values, such as a check status."""

    values: tuple[str, ...]

    def __str__(self) -> str:
        return "one of " + ", ".join(f'"{v}"' for v in self.values)


@dataclass(frozen=True, slots=True)
class ListT(Type):
    item: Type

    def __str__(self) -> str:
        return f"list of {self.item}"


@dataclass(frozen=True, slots=True)
class RecordT(Type):
    name: str
    fields: tuple[tuple[str, Type], ...]

    def field(self, name: str) -> Type | None:
        return next((t for n, t in self.fields if n == name), None)

    def field_names(self) -> list[str]:
        return [n for n, _ in self.fields]

    def __str__(self) -> str:
        return self.name


@dataclass(frozen=True, slots=True)
class Opt(Type):
    inner: Type

    def __str__(self) -> str:
        return f"{self.inner} (may be missing)"


def optional(t: Type, when: bool = True) -> Type:
    if not when or t is ERROR or isinstance(t, Opt):
        return t
    return Opt(t)


def strip(t: Type) -> Type:
    return t.inner if isinstance(t, Opt) else t


def is_optional(t: Type) -> bool:
    return isinstance(t, Opt)


def is_stringy(t: Type) -> bool:
    return t == STRING or isinstance(t, EnumT)


def same_kind(a: Type, b: Type) -> bool:
    """Can two (non-optional) values be compared for equality or put in one list?"""
    if a is ERROR or b is ERROR:
        return True
    if is_stringy(a) and is_stringy(b):
        return True
    if isinstance(a, ListT) and isinstance(b, ListT):
        return same_kind(a.item, b.item)
    return a == b


def join(a: Type, b: Type) -> Type:
    """The type of a value that is either an `a` or a `b` (assumes `same_kind`)."""
    if a is ERROR:
        return b
    if b is ERROR:
        return a
    if isinstance(a, EnumT) and isinstance(b, EnumT):
        return EnumT(tuple(dict.fromkeys(a.values + b.values)))
    if is_stringy(a) and is_stringy(b) and a != b:
        return STRING
    return a
