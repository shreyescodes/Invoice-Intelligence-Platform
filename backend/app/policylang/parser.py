"""Recursive-descent parser for declarations, precedence climbing for expressions.

Grammar (informal):

    module      := (const | policy)*
    const       := "const" NAME "=" expr
    policy      := "policy" NAME rule*
    rule        := "rule" NAME ["for" NAME "in" expr] "when" expr ACTION expr
    ACTION      := "review" | "deny" | "warn" | "fail"

    expr        := or
    or          := and ("or" and)*
    and         := not ("and" not)*
    not         := "not" not | comparison
    comparison  := coalesce [CMP coalesce | "is" ["not"] "null"]      -- never chained
    CMP         := "==" | "!=" | "<" | "<=" | ">" | ">=" | "in" | "not" "in"
    coalesce    := additive ["??" coalesce]
    additive    := term (("+" | "-") term)*
    term        := unary (("*" | "/") unary)*
    unary       := "-" unary | postfix
    postfix     := primary ("." NAME)*
    primary     := NUMBER ["days"] | STRING | "true" | "false" | "(" expr ")" | "[" exprs "]"
                 | NAME "(" NAME "in" expr ":" expr ")"     -- any / all / count / sum
                 | NAME "(" exprs ")" | NAME

A syntax error inside a rule is recorded and the parser skips to the next `rule`, `policy` or
`const`, so one mistake doesn't hide the others.
"""

from __future__ import annotations

from datetime import timedelta

from app.policylang.diagnostics import Diagnostic, Span, SyntaxProblem
from app.policylang.lexer import Kind, Lexer, Token
from app.policylang.syntax import (
    Binary,
    Call,
    ConstDecl,
    Expr,
    Interpolation,
    IsNull,
    ListLit,
    Literal,
    Member,
    Module,
    Name,
    PolicyBlock,
    Quantifier,
    Rule,
    Template,
    Unary,
)

ACTIONS = ("review", "deny", "warn", "fail")
QUANTIFIERS = frozenset({"any", "all", "count", "sum"})
_SYNC = frozenset({"rule", "policy", "const"})

OR, AND, NOT, COMPARE, COALESCE, ADD, MUL, UNARY = range(1, 9)
_BINARY = {
    "or": OR,
    "and": AND,
    "==": COMPARE,
    "!=": COMPARE,
    "<": COMPARE,
    "<=": COMPARE,
    ">": COMPARE,
    ">=": COMPARE,
    "in": COMPARE,
    "is": COMPARE,
    "??": COALESCE,
    "+": ADD,
    "-": ADD,
    "*": MUL,
    "/": MUL,
}
_ESCAPES = {"n": "\n", "t": "\t", "\\": "\\", '"': '"', "'": "'"}


class Parser:
    def __init__(self, source: str, lexer: Lexer | None = None, *, recover: bool = True) -> None:
        self.source = source
        self.lexer = lexer or Lexer(source)
        self.recover = recover
        self.diagnostics: list[Diagnostic] = []
        self._peeked: Token | None = None
        self.tok = Token(Kind.EOF, "", Span(0, 0))
        while True:
            try:
                self.tok = self.lexer.next()
                break
            except SyntaxProblem as problem:
                if not recover:
                    raise
                self.diagnostics.append(problem.diagnostic)

    # --- token helpers -------------------------------------------------------------------------

    def advance(self) -> Token:
        current = self.tok
        if self._peeked is not None:
            self.tok, self._peeked = self._peeked, None
        else:
            self.tok = self.lexer.next()
        return current

    def peek(self) -> Token:
        if self._peeked is None:
            self._peeked = self.lexer.next()
        return self._peeked

    def at_keyword(self, *words: str) -> bool:
        return self.tok.kind is Kind.KEYWORD and self.tok.text in words

    def at_op(self, op: str) -> bool:
        return self.tok.is_(Kind.OP, op)

    def expect_op(self, op: str, context: str = "") -> Token:
        if not self.at_op(op):
            where = f" {context}" if context else ""
            raise SyntaxProblem(f"expected '{op}'{where}, found {self.tok.describe()}", self.tok.span)
        return self.advance()

    def expect_keyword(self, word: str, context: str = "") -> Token:
        if not self.at_keyword(word):
            where = f" {context}" if context else ""
            raise SyntaxProblem(f"expected '{word}'{where}, found {self.tok.describe()}", self.tok.span)
        return self.advance()

    def ident(self, what: str) -> Token:
        if self.tok.kind is Kind.IDENT:
            return self.advance()
        if self.tok.kind is Kind.KEYWORD:
            raise SyntaxProblem(f"'{self.tok.text}' is a reserved word and can't be used as {what}", self.tok.span)
        raise SyntaxProblem(f"expected {what}, found {self.tok.describe()}", self.tok.span)

    def synchronize(self) -> None:
        while not (self.tok.kind is Kind.EOF or self.at_keyword(*_SYNC)):
            try:
                self.advance()
            except SyntaxProblem as problem:
                self.diagnostics.append(problem.diagnostic)

    # --- declarations ----------------------------------------------------------------------------

    def module(self) -> Module:
        consts: list[ConstDecl] = []
        policies: list[PolicyBlock] = []
        while self.tok.kind is not Kind.EOF:
            try:
                if self.at_keyword("const"):
                    consts.append(self.const_decl())
                elif self.at_keyword("policy"):
                    policies.append(self.policy_block())
                elif self.at_keyword("rule"):
                    self.diagnostics.append(
                        Diagnostic(
                            "rules must be inside a policy block (start one with 'policy <name>')", self.tok.span
                        )
                    )
                    self.rule()
                else:
                    raise SyntaxProblem(f"expected 'policy' or 'const', found {self.tok.describe()}", self.tok.span)
            except SyntaxProblem as problem:
                self.diagnostics.append(problem.diagnostic)
                if self.at_keyword(*_SYNC):
                    self.advance()  # the error was at the keyword itself; make progress
                self.synchronize()
        return Module(consts=consts, policies=policies)

    def const_decl(self) -> ConstDecl:
        self.expect_keyword("const")
        name = self.ident("a constant name")
        self.expect_op("=", f"after 'const {name.text}'")
        return ConstDecl(name=name.text, name_span=name.span, value=self.expression())

    def policy_block(self) -> PolicyBlock:
        self.expect_keyword("policy")
        name = self.ident("a policy name")
        block = PolicyBlock(name=name.text, name_span=name.span, rules=[])
        while not (self.tok.kind is Kind.EOF or self.at_keyword("policy", "const")):
            try:
                if not self.at_keyword("rule"):
                    raise SyntaxProblem(f"expected 'rule', found {self.tok.describe()}", self.tok.span)
                block.rules.append(self.rule())
            except SyntaxProblem as problem:
                self.diagnostics.append(problem.diagnostic)
                if self.at_keyword("rule"):
                    self.advance()
                self.synchronize()
        return block

    def rule(self) -> Rule:
        self.expect_keyword("rule")
        name = self.ident("a rule name")
        loop_var: Token | None = None
        collection: Expr | None = None
        if self.at_keyword("for"):
            self.advance()
            loop_var = self.ident("a loop variable")
            self.expect_keyword("in", f"after 'for {loop_var.text}'")
            collection = self.expression()
        self.expect_keyword("when", "and a condition")
        condition = self.expression()
        if not self.at_keyword(*ACTIONS):
            raise SyntaxProblem(
                f"expected an action ({', '.join(ACTIONS)}) after the condition, found {self.tok.describe()}",
                self.tok.span,
            )
        action = self.advance()
        return Rule(
            name=name.text,
            name_span=name.span,
            loop_var=loop_var.text if loop_var else None,
            loop_span=loop_var.span if loop_var else None,
            collection=collection,
            condition=condition,
            action=action.text,
            action_span=action.span,
            message=self.expression(),
        )

    # --- expressions -----------------------------------------------------------------------------

    def _infix(self) -> tuple[str, int] | None:
        tok = self.tok
        if tok.kind is Kind.OP or tok.kind is Kind.KEYWORD:
            if tok.text in _BINARY:
                return tok.text, _BINARY[tok.text]
            if tok.is_(Kind.KEYWORD, "not") and self.peek().is_(Kind.KEYWORD, "in"):
                return "not in", COMPARE
        return None

    def expression(self, min_prec: int = OR) -> Expr:
        left = self.prefix()
        compared = False
        while (infix := self._infix()) is not None:
            op, prec = infix
            if prec < min_prec:
                break
            op_tok = self.advance()
            if prec == COMPARE and compared:
                raise SyntaxProblem("comparisons can't be chained; combine them with 'and'", op_tok.span)
            compared = prec == COMPARE
            if op == "not in":
                self.advance()  # the 'in'
            if op == "is":
                negated = self.at_keyword("not")
                if negated:
                    self.advance()
                end = self.expect_keyword("null", "after 'is'" if not negated else "after 'is not'")
                left = IsNull(span=left.span.to(end.span), operand=left, negated=negated)
                continue
            # '??' is right-associative; everything else is left-associative.
            right = self.expression(prec if op == "??" else prec + 1)
            left = Binary(span=left.span.to(right.span), op=op, left=left, right=right, op_span=op_tok.span)
        return left

    def prefix(self) -> Expr:
        if self.at_keyword("not"):
            tok = self.advance()
            operand = self.expression(COMPARE)
            return Unary(span=tok.span.to(operand.span), op="not", operand=operand)
        if self.at_op("-"):
            tok = self.advance()
            operand = self.expression(UNARY)
            return Unary(span=tok.span.to(operand.span), op="-", operand=operand)
        return self.postfix()

    def postfix(self) -> Expr:
        expr = self.primary()
        while self.at_op("."):
            self.advance()
            name = self.ident("a field name")
            expr = Member(span=expr.span.to(name.span), obj=expr, name=name.text, name_span=name.span)
        return expr

    def primary(self) -> Expr:
        tok = self.tok
        if tok.kind is Kind.NUMBER:
            self.advance()
            assert tok.number is not None
            if self.tok.kind is Kind.IDENT and self.tok.text in ("day", "days"):
                unit = self.advance()
                if tok.number != tok.number.to_integral_value():
                    raise SyntaxProblem("durations are whole days", tok.span.to(unit.span))
                return Literal(span=tok.span.to(unit.span), value=timedelta(days=int(tok.number)))
            return Literal(span=tok.span, value=tok.number)
        if tok.kind is Kind.STRING:
            self.advance()
            return self.template(tok)
        if tok.kind is Kind.KEYWORD and tok.text in ("true", "false"):
            self.advance()
            return Literal(span=tok.span, value=tok.text == "true")
        if tok.is_(Kind.KEYWORD, "null"):
            raise SyntaxProblem("use 'is null' to test for a missing value, or '??' to supply a default", tok.span)
        if self.at_op("("):
            self.advance()
            inner = self.expression()
            self.expect_op(")", "to close the parenthesis")
            return inner
        if self.at_op("["):
            return self.list_literal()
        if tok.kind is Kind.IDENT:
            self.advance()
            if self.at_op("("):
                return self.call(tok)
            return Name(span=tok.span, name=tok.text)
        raise SyntaxProblem(f"expected an expression, found {tok.describe()}", tok.span)

    def list_literal(self) -> ListLit:
        start = self.advance()
        items: list[Expr] = []
        while not self.at_op("]"):
            items.append(self.expression())
            if not self.at_op(","):
                break
            self.advance()
        end = self.expect_op("]", "to close the list")
        return ListLit(span=start.span.to(end.span), items=items)

    def call(self, name: Token) -> Expr:
        self.advance()  # '('
        if name.text in QUANTIFIERS and self.tok.kind is Kind.IDENT and self.peek().is_(Kind.KEYWORD, "in"):
            var = self.advance()
            self.advance()  # 'in'
            collection = self.expression()
            self.expect_op(":", f"after the list in {name.text}(...)")
            body = self.expression()
            end = self.expect_op(")", f"to close {name.text}(...)")
            return Quantifier(
                span=name.span.to(end.span),
                kind=name.text,
                var=var.text,
                var_span=var.span,
                collection=collection,
                body=body,
            )
        args: list[Expr] = []
        while not self.at_op(")"):
            args.append(self.expression())
            if not self.at_op(","):
                break
            self.advance()
        end = self.expect_op(")", f"to close {name.text}(...)")
        return Call(span=name.span.to(end.span), func=name.text, func_span=name.span, args=args)

    # --- string templates --------------------------------------------------------------------------

    def template(self, tok: Token) -> Expr:
        """Split a string into literal text and `{expr[:spec]}` holes, working on the raw source so that
        errors inside a hole point at the right column."""
        src = self.source
        pos, end = tok.span.start + 1, tok.span.end - 1
        parts: list[str | Interpolation] = []
        text: list[str] = []
        while pos < end:
            ch = src[pos]
            if ch == "\\":
                escaped = src[pos + 1] if pos + 1 < end else ""
                if escaped not in _ESCAPES:
                    raise SyntaxProblem(f"unknown escape '\\{escaped}'", Span(pos, pos + 2))
                text.append(_ESCAPES[escaped])
                pos += 2
            elif src.startswith("{{", pos) or src.startswith("}}", pos):
                text.append(ch)
                pos += 2
            elif ch == "}":
                raise SyntaxProblem("single '}' in a string; write '}}' for a literal brace", Span(pos, pos + 1))
            elif ch == "{":
                if text:
                    parts.append("".join(text))
                    text = []
                hole, pos = self._interpolation(pos, end)
                parts.append(hole)
            else:
                text.append(ch)
                pos += 1
        if text:
            parts.append("".join(text))
        if all(isinstance(p, str) for p in parts):
            return Literal(span=tok.span, value="".join(p for p in parts if isinstance(p, str)))
        return Template(span=tok.span, parts=parts)

    def _interpolation(self, open_brace: int, end: int) -> tuple[Interpolation, int]:
        inner = Parser(self.source, Lexer(self.source, open_brace + 1, end), recover=False)
        if inner.tok.kind is Kind.EOF or inner.at_op("}"):
            raise SyntaxProblem(
                "empty '{}' in a string; write '{{' for a literal brace", Span(open_brace, open_brace + 1)
            )
        expr = inner.expression()
        spec: str | None = None
        if inner.at_op(":"):
            close = self.source.find("}", inner.tok.span.end, end)
            if close == -1:
                raise SyntaxProblem("unclosed '{' in a string", Span(open_brace, end))
            spec = self.source[inner.tok.span.end : close]
        elif inner.at_op("}"):
            close = inner.tok.span.start
        else:
            raise SyntaxProblem(
                f"expected '}}' or ':format' after the expression, found {inner.tok.describe()}", inner.tok.span
            )
        return Interpolation(expr=expr, spec=spec, span=Span(open_brace, close + 1)), close + 1


def parse(source: str) -> tuple[Module, list[Diagnostic]]:
    parser = Parser(source)
    module = parser.module()
    return module, parser.diagnostics
