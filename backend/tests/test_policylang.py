"""The policy language on its own: lexing, parsing, type checking, compilation and evaluation."""

from __future__ import annotations

import operator
import random
from collections.abc import Callable
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

import pytest

from app.policylang import (
    BOOL,
    DATE,
    NUMBER,
    STRING,
    EnumT,
    InputError,
    ListT,
    Opt,
    PolicyError,
    RecordT,
    SectionSpec,
    compile_expression,
    compile_policy,
)
from app.policylang.diagnostics import line_col

STATUS = EnumT(("pass", "warn", "fail"))
CHECK = RecordT("check", (("code", STRING), ("status", STATUS), ("message", STRING)))
LINE = RecordT("line", (("amount", NUMBER), ("quantity", NUMBER)))
INVOICE = RecordT("invoice", (("total", Opt(NUMBER)), ("date", Opt(DATE)), ("lines", ListT(LINE))))
INPUTS = (("invoice", INVOICE), ("checks", ListT(CHECK)), ("today", DATE), ("flag", BOOL))
SECTIONS = [
    SectionSpec("routing", INPUTS, ("review",), required=True),
    SectionSpec("approval", INPUTS, ("deny",)),
    SectionSpec("checks", INPUTS, ("warn", "fail"), reserved_names=frozenset({"DATES"})),
]
NUM = Opt(NUMBER)


def env(**overrides: Any) -> dict[str, Any]:
    values: dict[str, Any] = {
        "invoice": {
            "total": Decimal("1200.00"),
            "date": date(2024, 3, 1),
            "lines": [{"amount": Decimal("1000"), "quantity": 2}, {"amount": Decimal("200"), "quantity": 1}],
        },
        "checks": [
            {"code": "A", "status": "pass", "message": "a ok"},
            {"code": "B", "status": "warn", "message": "b looks odd"},
            {"code": "C", "status": "fail", "message": "c is wrong"},
        ],
        "today": date(2024, 6, 1),
        "flag": True,
    }
    values.update(overrides)
    return values


def run(rules: str, section: str = "routing", **overrides: Any) -> list[tuple[str, str]]:
    policy = compile_policy(
        f"policy {section}\n{rules}" + ("\npolicy routing" if section != "routing" else ""), SECTIONS
    )
    return [(f.rule, f.message) for f in policy.run(section, env(**overrides))]


def errors(source: str) -> list[tuple[str, int, int]]:
    """Compile and return (message, line, column) for every diagnostic."""
    with pytest.raises(PolicyError) as caught:
        compile_policy(source, SECTIONS, "test.rules")
    return [(d.message, *line_col(source, d.span.start)) for d in caught.value.diagnostics]


def value(source: str, inputs: tuple[tuple[str, Any], ...] = (), **values: Any) -> Any:
    return compile_expression(source, inputs)(values)


# --- Evaluation ------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("1 + 2 * 3", Decimal(7)),
        ("(1 + 2) * 3", Decimal(9)),
        ("-2 * 3 + 10", Decimal(4)),
        ("10 - 4 - 3", Decimal(3)),  # left-associative
        ("1 / 4", Decimal("0.25")),
        ("0.1 + 0.2 == 0.3", True),  # decimal, not float
        ("1_000_000 > 999999", True),
        ("not 1 == 2", True),
        ("true or false and false", True),  # 'and' binds tighter than 'or'
        ('"in" in ["in", "out"]', True),
        ('"x" not in ["in", "out"]', True),
        ('"a" + "b"', "ab"),
        ("abs(-3)", Decimal(3)),
        ("round(2.345, 2)", Decimal("2.35")),
        ("round(2.5)", Decimal(3)),
        ("min(3, 1, 2) + max(3, 1, 2)", Decimal(4)),
        ('len("hello") + len([1, 2])', Decimal(7)),
        ('upper("ab") + lower("CD")', "ABcd"),
        ('contains("Kaveri Industrial", "industrial")', True),
        ('starts_with("INV-001", "inv")', True),
        ("count(n in [1, 2, 3, 4]: n > 2)", Decimal(2)),
        ("sum(n in [1, 2, 3]: n * 2)", Decimal(12)),
        ("any(n in [1, 2]: n > 1) and all(n in [1, 2]: n > 0)", True),
        ("count(a in [1, 2]: any(b in [1, 2, 3]: b > a))", Decimal(2)),  # nested quantifiers
        ("days(30 days + 2 days)", Decimal(32)),
        ("2 * 1 day == 2 days", True),
    ],
)
def test_expressions(source: str, expected: Any) -> None:
    assert value(source) == expected


def test_missing_values_propagate_like_sql_null() -> None:
    x = (("x", NUM),)
    assert value("x + 1", x, x=None) is None
    assert value("x > 1", x, x=None) is None
    assert value("x is null", x, x=None) is True
    assert value("x is not null", x, x=Decimal(1)) is True
    assert value("x ?? 7", x, x=None) == Decimal(7)
    assert value("x ?? 7", x, x=Decimal(2)) == Decimal(2)
    assert value("1 / x", x, x=Decimal(0)) is None  # no answer, not an exception
    assert value("round(x, 0.5)", x, x=Decimal(1)) is None


@pytest.mark.parametrize(
    ("a", "b", "and_", "or_"),
    [
        (True, None, None, True),
        (False, None, False, None),
        (None, None, None, None),
        (None, True, None, True),
        (None, False, False, None),
    ],
)
def test_three_valued_logic(a: bool | None, b: bool | None, and_: bool | None, or_: bool | None) -> None:
    inputs = (("a", Opt(BOOL)), ("b", Opt(BOOL)))
    assert value("a and b", inputs, a=a, b=b) is and_
    assert value("a or b", inputs, a=a, b=b) is or_


def test_quantifiers_over_missing_values() -> None:
    xs = (("xs", ListT(NUM)),)
    assert value("any(x in xs: x > 1)", xs, xs=[None, Decimal(2)]) is True
    assert value("any(x in xs: x > 1)", xs, xs=[None, Decimal(0)]) is None
    assert value("all(x in xs: x > 1)", xs, xs=[None, Decimal(0)]) is False
    assert value("all(x in xs: x > 1)", xs, xs=[]) is True
    assert value("count(x in xs: x > 1)", xs, xs=[None, Decimal(5)]) == Decimal(1)
    assert value("sum(x in xs: x)", xs, xs=[None, Decimal(5), Decimal(1)]) == Decimal(6)
    maybe = (("xs", Opt(ListT(NUMBER))),)
    assert value("count(x in xs: x > 1)", maybe, xs=None) is None


def test_dates_and_durations() -> None:
    d = (("d", DATE), ("today", DATE))
    assert value("d < today - 180 days", d, d=date(2024, 1, 1), today=date(2024, 12, 1)) is True
    assert value("days(today - d)", d, d=date(2024, 1, 1), today=date(2024, 1, 31)) == Decimal(30)
    assert value("d + 1 day", d, d=date(2024, 2, 28), today=date(2024, 1, 1)) == date(2024, 2, 29)
    n = (("n", NUMBER),)
    assert value("n * 1 day", n, n=Decimal("1.5")) is None  # durations are whole days
    assert value("n * 1 day", n, n=Decimal(3)) == timedelta(days=3)


def test_for_rules_fire_once_per_matching_item() -> None:
    fired = run('rule flagged\n for c in checks\n when c.status != "pass"\n review "{c.code}: {c.message}"')
    assert fired == [("flagged", "B: b looks odd"), ("flagged", "C: c is wrong")]


def test_rules_fire_in_file_order_and_only_when_true() -> None:
    rules = """
    rule big when invoice.total > 1000 review "big"
    rule unknown when invoice.total > 1000 review "never seen when the total is missing"
    rule small when invoice.total < 1000 review "small"
    """
    assert run(rules) == [("big", "big"), ("unknown", "never seen when the total is missing")]
    blank_total = env()["invoice"] | {"total": None}
    assert run(rules, invoice=blank_total) == []


def test_message_templates() -> None:
    rules = r"""
    rule t when flag
      review "Total {invoice.total:,.2f} on {invoice.date:%d %b %Y}; {{literal}} \"q\" {invoice.total * 2}"
    """
    assert run(rules) == [("t", 'Total 1,200.00 on 01 Mar 2024; {literal} "q" 2400.00')]
    missing = env()["invoice"] | {"total": None}
    assert run('rule t when flag review "Total {invoice.total:,.2f}"', invoice=missing) == [("t", "Total n/a")]
    assert run('rule t when flag review "{days(today - invoice.date) * 1 day} and {flag}"') == [
        ("t", "92 days and true")
    ]


def test_constants_are_folded_and_can_build_on_each_other() -> None:
    source = """
    const LIMIT = 1_000
    const DOUBLE = LIMIT * 2
    const STATUSES = ["warn", "fail"]
    policy routing
    rule over when invoice.total > LIMIT and invoice.total < DOUBLE review "between {LIMIT} and {DOUBLE}"
    rule bad for c in checks when c.status in STATUSES review c.code
    """
    policy = compile_policy(source, SECTIONS)
    fired = [(f.rule, f.message) for f in policy.run("routing", env())]
    assert fired == [("over", "between 1000 and 2000"), ("bad", "B"), ("bad", "C")]


def test_policy_version_tracks_the_source() -> None:
    a = compile_policy("policy routing\nrule r when flag review 'x'", SECTIONS)
    b = compile_policy("policy routing\nrule r when flag review 'y'", SECTIONS)
    assert a.version != b.version
    assert a.version == compile_policy("policy routing\nrule r when flag review 'x'", SECTIONS).version


def test_absent_optional_section_fires_nothing() -> None:
    policy = compile_policy("policy routing\nrule r when flag review 'x'", SECTIONS)
    assert policy.run("checks", env()) == []
    assert policy.rule_names("routing") == ["r"]


# --- Inputs are checked against the schema -------------------------------------------------------------


def test_inputs_are_coerced_to_decimals() -> None:
    compiled = compile_expression("x * 2", (("x", NUMBER),))
    assert compiled({"x": 0.1}) == Decimal("0.2")  # via str(), so 0.1 means 0.1
    assert compiled({"x": 3}) == Decimal(6)


@pytest.mark.parametrize(
    ("ty", "bad"),
    [
        (NUMBER, None),
        (NUMBER, "12"),
        (NUMBER, True),
        (NUMBER, float("nan")),
        (STRING, 5),
        (STATUS, "failed"),
        (DATE, "2024-01-01"),
        (ListT(NUMBER), 5),
        (RecordT("r", (("a", NUMBER),)), {"b": 1}),
    ],
)
def test_inputs_that_break_the_schema_are_rejected(ty: Any, bad: Any) -> None:
    compiled = compile_expression("len([1])", (("x", ty),))
    with pytest.raises(InputError):
        compiled({"x": bad})


def test_missing_input_is_reported() -> None:
    policy = compile_policy("policy routing\nrule r when flag review 'x'", SECTIONS)
    with pytest.raises(InputError, match="needs input 'flag'"):
        policy.run("routing", {k: v for k, v in env().items() if k != "flag"})


# --- Compile-time errors ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("body", "message"),
    [
        ("rule r when invoce.total > 1 review 'x'", "unknown name 'invoce'; did you mean 'invoice'?"),
        ("rule r when invoice.totl > 1 review 'x'", "invoice has no field 'totl'; did you mean 'total'?"),
        ("rule r when invoice.total.x > 1 review 'x'", "has no field 'x'"),
        ('rule r for c in checks when c.status == "failed" review "x"', "did you mean 'fail'?"),
        ('rule r for c in checks when c.status in ["fail", "pas"] review "x"', '"pas" is never a value'),
        ("rule r when invoice.total review 'x'", "the condition must be true or false"),
        ("rule r when flag review invoice.total", "the message must be text"),
        ("rule r for c in checks when flag review c.code + invoice.date", "can't apply '+'"),
        ("rule r when invoice.total > 'x' review 'x'", "'>' compares numbers, dates or durations"),
        ("rule r when invoice.date == 5 review 'x'", "can't compare"),
        ("rule r when flag ?? true review 'x'", "never missing, so '??' has no effect"),
        ("rule r when flag is null review 'x'", "is never missing"),
        ("rule r when invoice.total ?? 'none' > 1 review 'x'", "the default must be a number"),
        ("rule r when flag deny 'x'", "'deny' can't be used in policy routing; use 'review'"),
        ("rule r when flag review 'x {invoice.total:.2q}'", "not a valid format for number"),
        ("rule r when flag review 'x {flag:>5}'", "format specs apply to numbers, dates and text"),
        ("rule r when flag review 'x {checks}'", "can't be put into a message"),
        ("rule r when flag review invoice.date ?? 'x'", "the default must be a date"),
        ("rule r for x in invoice.total when flag review 'x'", "needs a list"),
        ("rule r for flag in checks when true review 'x'", "'flag' is already defined"),
        ("rule r when count(c in checks: c.code) > 1 review 'x'", "needs true or false after ':'"),
        ("rule r when sum(c in checks: c.code) > 1 review 'x'", "needs a number after ':'"),
        ("rule r when lenn(checks) > 1 review 'x'", "unknown function 'lenn'; did you mean 'len'?"),
        ("rule r when len(1) > 1 review 'x'", "len() needs a list or text"),
        ("rule r when abs(1, 2) > 1 review 'x'", "abs() takes 1 argument(s)"),
        ("rule r when any(checks) review 'x'", "write any(item in list: ...)"),
        ("rule r when 1 in [1, 'a'] review 'x'", "this list mixes number and string"),
        ("rule r when 1 in [] review 'x'", "empty lists aren't allowed"),
        ("rule r when flag and 1 review 'x'", "'and' needs true/false on both sides"),
        ("rule r when -flag review 'x'", "'-' needs number or duration"),
        ("rule r when 1 < 2 review 'x'", "doesn't depend on the invoice: it is always true"),
        ("rule r when flag review invoice.date", "the message must be text"),
        ("rule r for c in checks when flag review 'x'\nrule r when flag review 'y'", "already a rule named 'r'"),
    ],
)
def test_checker_errors(body: str, message: str) -> None:
    found = errors(f"policy routing\n{body}\n")
    assert any(message in m for m, _, _ in found), found


@pytest.mark.parametrize(
    ("source", "message"),
    [
        ("policy routing\nrule r when flag review 'x' 'y'", "expected 'rule', found a string"),
        ("policy routing\nrule r when 1 < 2 < 3 review 'x'", "comparisons can't be chained"),
        ("policy routing\nrule r when flag && flag review 'x'", "use 'and', 'or' and 'not'"),
        ("policy routing\nrule r when flag review 'unterminated", "unterminated string"),
        ("policy routing\nrule r when x == null review 'x'", "use 'is null'"),
        ("policy routing\nrule r flag review 'x'", "expected 'when' and a condition"),
        ("policy routing\nrule r when flag 'x'", "expected an action (review, deny, warn, fail)"),
        ("policy routing\nrule when when flag review 'x'", "'when' is a reserved word"),
        ("policy routing\nrule r when flag review '{}'", "empty '{}' in a string"),
        ("policy routing\nrule r when flag review 'a } b'", "single '}' in a string"),
        ("policy routing\nrule r when flag review '{flag'", "expected '}' or ':format'"),
        ("policy routing\nrule r when flag review 'a\\q'", "unknown escape"),
        ("policy routing\nrule r when 12ab review 'x'", "malformed number"),
        ("policy routing\nrule r when 1.5 days > 1 day review 'x'", "durations are whole days"),
        ("rule r when flag review 'x'\npolicy routing\nrule s when flag review 'x'", "rules must be inside a policy"),
        ("policy routing\nrule r when flag review 'x'\npolicy routing", "defined twice"),
        ("policy routng\nrule r when flag review 'x'", "unknown policy 'routng'; did you mean 'routing'?"),
        ("policy checks\nrule r when flag warn 'x'", "missing 'policy routing'"),
        ("policy routing\nrule r when flag review 'x'\npolicy checks\nrule dates when flag warn 'x'", "taken by"),
        ("const X = invoice.total\npolicy routing\nrule r when flag review 'x'", "can't use 'invoice'"),
        ("const X = 1 / 0\npolicy routing\nrule r when flag review 'x'", "has no value"),
        ("const X = 1\nconst X = 2\npolicy routing\nrule r when flag review 'x'", "already defined"),
        ("const flag = 1\npolicy routing\nrule r when flag review 'x'", "is a policy input"),
    ],
)
def test_syntax_and_declaration_errors(source: str, message: str) -> None:
    found = errors(source)
    assert any(message in m for m, _, _ in found), found


def test_all_errors_are_reported_with_positions() -> None:
    source = (
        "policy routing\n"
        "rule a when invoce.total > 1 review 'x'\n"  # unknown name
        "rule b when flag review 'x' 'y'\n"  # syntax error; parser resynchronises
        "rule c for c in checks when c.status == 'failed' review 'x'\n"  # bad enum value
    )
    found = errors(source)
    assert [(line, col) for _, line, col in found] == [(2, 13), (3, 29), (4, 41)]


def test_error_rendering_points_at_the_problem() -> None:
    with pytest.raises(PolicyError) as caught:
        compile_policy("policy routing\nrule r when invoice.totl > 1 review 'x'\n", SECTIONS, "ap.rules")
    assert str(caught.value).splitlines()[2:] == [
        "ap.rules:2:21: error: invoice has no field 'totl'; did you mean 'total'? (fields: total, date, lines)",
        "    2 | rule r when invoice.totl > 1 review 'x'",
        "      |                     ^^^^",
    ]


# --- Differential test against an independent reference evaluator -------------------------------------

Ref = Callable[[dict[str, Decimal | None]], Any]


def _num(rng: random.Random, depth: int) -> tuple[str, Ref, bool]:
    """A random numeric expression: (source, reference evaluator, may it be missing?)."""
    if depth <= 0 or rng.random() < 0.25:
        if rng.random() < 0.5:
            name = rng.choice("xyz")
            return name, lambda e: e[name], True
        n = Decimal(rng.randint(-5, 5))
        return (f"({n})" if n < 0 else str(n)), lambda _e: n, False
    ls, lf, lopt = _num(rng, depth - 1)
    rs, rf, ropt = _num(rng, depth - 1)
    op = rng.choice(["+", "-", "*", "/", "??"] if lopt else ["+", "-", "*", "/"])
    if op == "??":
        return f"({ls} ?? {rs})", lambda e: a if (a := lf(e)) is not None else rf(e), ropt

    def ref(e: dict[str, Decimal | None]) -> Decimal | None:
        a, b = lf(e), rf(e)
        if a is None or b is None or (op == "/" and b == 0):
            return None
        return {"+": a + b, "-": a - b, "*": a * b, "/": a / b if b else a}[op]

    return f"({ls} {op} {rs})", ref, lopt or ropt


def _bool(rng: random.Random, depth: int) -> tuple[str, Ref]:
    if depth <= 0 or rng.random() < 0.3:
        ls, lf, lopt = _num(rng, 2)
        if lopt and rng.random() < 0.2:
            return f"({ls} is null)", lambda e: lf(e) is None
        rs, rf, _ = _num(rng, 2)
        op = rng.choice(["==", "!=", "<", "<=", ">", ">="])
        compare = {"==": operator.eq, "!=": operator.ne, "<": operator.lt, "<=": operator.le, ">": operator.gt}.get(
            op, operator.ge
        )
        return f"({ls} {op} {rs})", lambda e: None if (a := lf(e)) is None or (b := rf(e)) is None else compare(a, b)
    kind = rng.choice(["and", "or", "not"])
    ls, lf = _bool(rng, depth - 1)
    if kind == "not":
        return f"(not {ls})", lambda e: None if (a := lf(e)) is None else not a
    rs, rf = _bool(rng, depth - 1)

    def kleene(e: dict[str, Decimal | None]) -> bool | None:
        a, b = lf(e), rf(e)
        if kind == "and":
            return False if False in (a, b) else None if None in (a, b) else True
        return True if True in (a, b) else None if None in (a, b) else False

    return f"({ls} {kind} {rs})", kleene


def test_compiled_code_agrees_with_a_reference_evaluator() -> None:
    rng = random.Random(20241103)
    inputs = (("x", NUM), ("y", NUM), ("z", NUM))
    pool = [None, Decimal(0), Decimal(1), Decimal(-2), Decimal("2.5"), Decimal(7)]
    for _ in range(400):
        source, ref = _bool(rng, 3) if rng.random() < 0.6 else _num(rng, 4)[:2]
        compiled = compile_expression(source, inputs)
        for _ in range(6):
            e = {name: rng.choice(pool) for name in "xyz"}
            assert compiled(e) == ref(e), (source, e)
