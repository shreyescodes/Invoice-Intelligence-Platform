"""Accounts-payable policy: extra checks, when an invoice may skip human review, and who may approve it.

The rules live in a policy file written in the policy language (`app.policylang`). The file shipped in
`default_policy.rules` encodes the platform's standard policy; POLICY_FILE points at a replacement.
This module declares what rules can see and do, and turns invoices into rule inputs.

Segregation of duties and the approver-role requirement are enforced in `invoices.py`, not here:
the policy file can add restrictions on approval but can't remove those controls.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date
from functools import lru_cache
from pathlib import Path
from typing import Any

from app.config import Settings
from app.db import utcnow
from app.models import CheckStatus, Invoice, InvoiceCheck, User, UserRole, Vendor
from app.policylang import (
    DATE,
    NUMBER,
    STRING,
    EnumT,
    Firing,
    ListT,
    Opt,
    Policy,
    RecordT,
    SectionSpec,
    compile_policy,
)
from app.services.validation import BUILT_IN_CHECK_CODES

DEFAULT_POLICY_FILE = Path(__file__).with_name("default_policy.rules")

# Settings that rules may read as `config.<name>`. Deliberately a short allow-list: no secrets.
CONFIG_FIELDS = (
    "auto_approve_limit",
    "approver_limit",
    "anomaly_review_threshold",
    "min_extraction_confidence",
    "price_tolerance_pct",
    "amount_tolerance",
)

CHECK = RecordT(
    "check",
    (("code", STRING), ("status", EnumT(tuple(s.value for s in CheckStatus))), ("message", STRING)),
)
LINE = RecordT(
    "line",
    (
        ("number", NUMBER),
        ("description", STRING),
        ("quantity", NUMBER),
        ("unit_price", NUMBER),
        ("amount", NUMBER),
        ("po_item", Opt(STRING)),
    ),
)
INVOICE = RecordT(
    "invoice",
    (
        ("number", Opt(STRING)),
        ("po_number", Opt(STRING)),
        ("vendor_name", Opt(STRING)),
        ("vendor_tax_id", Opt(STRING)),
        ("currency", STRING),
        ("date", Opt(DATE)),
        ("due_date", Opt(DATE)),
        ("subtotal", Opt(NUMBER)),
        ("tax", Opt(NUMBER)),
        ("total", Opt(NUMBER)),
        ("lines", ListT(LINE)),
    ),
)
VENDOR = RecordT(
    "vendor",
    (
        ("erp_id", STRING),
        ("name", STRING),
        ("tax_id", Opt(STRING)),
        ("city", Opt(STRING)),
        ("currency", STRING),
        ("payment_terms_days", NUMBER),
    ),
)
ANOMALY = RecordT("anomaly", (("score", Opt(NUMBER)), ("reasons", ListT(STRING))))
EXTRACTION = RecordT("extraction", (("confidence", Opt(NUMBER)), ("method", Opt(STRING))))
CONFIG = RecordT("config", tuple((name, NUMBER) for name in CONFIG_FIELDS))
APPROVER = RecordT("approver", (("role", EnumT(tuple(r.value for r in UserRole))), ("email", STRING), ("name", STRING)))

INVOICE_INPUTS = (
    ("invoice", INVOICE),
    ("vendor", Opt(VENDOR)),  # missing when the vendor isn't in the vendor master
    ("checks", ListT(CHECK)),
    ("anomaly", ANOMALY),
    ("extraction", EXTRACTION),
    ("config", CONFIG),
    ("today", DATE),
)
SECTIONS = (
    SectionSpec(
        "checks",
        INVOICE_INPUTS,
        ("warn", "fail"),
        description="extra validation checks, shown to reviewers next to the built-in ones",
        reserved_names=BUILT_IN_CHECK_CODES,
    ),
    SectionSpec(
        "routing",
        INVOICE_INPUTS,
        ("review",),
        required=True,
        description="reasons an invoice can't be approved automatically",
    ),
    SectionSpec(
        "approval",
        (*INVOICE_INPUTS, ("approver", APPROVER)),
        ("deny",),
        required=True,
        description="restrictions on who may approve an invoice",
    ),
)


@lru_cache(maxsize=8)
def load_policy(path: Path = DEFAULT_POLICY_FILE) -> Policy:
    """Compile a policy file (cached per path). Raises PolicyError, listing every problem in the file."""
    return compile_policy(path.read_text(encoding="utf-8"), SECTIONS, filename=str(path))


def get_policy(settings: Settings) -> Policy:
    return load_policy(settings.policy_file or DEFAULT_POLICY_FILE)


# --- Rule inputs -----------------------------------------------------------------------------------


def check_inputs(checks: Iterable[InvoiceCheck]) -> list[dict[str, Any]]:
    return [{"code": c.code, "status": c.status, "message": c.message} for c in checks]


def invoice_inputs(
    invoice: Invoice, settings: Settings, *, vendor: Vendor | None, today: date | None = None
) -> dict[str, Any]:
    """What a rule sees of an invoice. `vendor` is passed explicitly because during processing the
    matched vendor is known before the invoice's relationship is refreshed."""
    return {
        "invoice": {
            "number": invoice.invoice_number,
            "po_number": invoice.po_number,
            "vendor_name": invoice.vendor_name,
            "vendor_tax_id": invoice.vendor_tax_id,
            "currency": invoice.currency,
            "date": invoice.invoice_date,
            "due_date": invoice.due_date,
            "subtotal": invoice.subtotal,
            "tax": invoice.tax_amount,
            "total": invoice.total_amount,
            "lines": [
                {
                    "number": li.line_no,
                    "description": li.description,
                    "quantity": li.quantity,
                    "unit_price": li.unit_price,
                    "amount": li.amount,
                    "po_item": li.po_item,
                }
                for li in invoice.line_items
            ],
        },
        "vendor": None
        if vendor is None
        else {
            "erp_id": vendor.erp_id,
            "name": vendor.name,
            "tax_id": vendor.tax_id,
            "city": vendor.city,
            "currency": vendor.currency,
            "payment_terms_days": vendor.payment_terms_days,
        },
        "checks": check_inputs(invoice.checks),
        "anomaly": {"score": invoice.anomaly_score, "reasons": list(invoice.anomaly_reasons or [])},
        "extraction": {"confidence": invoice.extraction_confidence, "method": invoice.extraction_method},
        "config": {name: getattr(settings, name) for name in CONFIG_FIELDS},
        "today": today or utcnow().date(),
    }


# --- Decisions -------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class PolicyDecision:
    auto_approve: bool
    reasons: list[str]
    policy_version: str


def custom_checks(policy: Policy, inputs: dict[str, Any]) -> list[InvoiceCheck]:
    """Checks added by the policy file's `checks` section. The rule name becomes the check code."""
    return [
        InvoiceCheck(
            code=firing.rule.upper()[:40],
            status=CheckStatus(firing.action),
            message=firing.message[:500],
            details={"policy_rule": firing.rule, "policy_version": policy.version},
        )
        for firing in policy.run("checks", inputs)
    ]


def evaluate_policy(policy: Policy, inputs: dict[str, Any]) -> PolicyDecision:
    """Auto-approve only when no routing rule fires. Every rule that fires contributes a reason, so the
    reviewer knows exactly what to look at."""
    reasons = [firing.message for firing in policy.run("routing", inputs)]
    return PolicyDecision(auto_approve=not reasons, reasons=reasons, policy_version=policy.version)


def approval_denial(policy: Policy, inputs: dict[str, Any], approver: User) -> Firing | None:
    """The first approval rule that forbids this user from approving this invoice, if any."""
    approver_input = {"role": approver.role, "email": approver.email, "name": approver.full_name}
    fired = policy.run("approval", {**inputs, "approver": approver_input})
    return fired[0] if fired else None
