"""The accounts-payable policy: the shipped rules, custom rules end to end, and policy loading."""

from __future__ import annotations

import dataclasses
import random
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.cli import main as cli
from app.config import Settings
from app.db import get_session_factory
from app.demo.invoice_pdf import Line
from app.models import AuditEvent, CheckStatus, Invoice, InvoiceCheck, User, UserRole
from app.policylang import PolicyError
from app.services.pipeline import PipelineServices
from app.services.policy import (
    DEFAULT_POLICY_FILE,
    approval_denial,
    evaluate_policy,
    invoice_inputs,
    load_policy,
)
from app.worker import Worker
from tests.conftest import kaveri_invoice
from tests.test_pipeline import detail, upload

# --- The shipped policy reproduces the rules it replaced -------------------------------------------


def legacy_routing_reasons(
    checks: list[InvoiceCheck], score: float | None, total: Decimal | None, confidence: float, s: Settings
) -> list[str]:
    """The straight-through policy as it was hard-coded before the policy language existed."""
    reasons = [c.message for c in checks if c.status is CheckStatus.FAIL]
    reasons += [c.message for c in checks if c.status is CheckStatus.WARN]
    if score is not None and score >= s.anomaly_review_threshold:
        reasons.append(f"Anomaly score {score:.2f} is above the review threshold ({s.anomaly_review_threshold:.2f})")
    if total is not None and total > s.auto_approve_limit:
        reasons.append(f"Amount exceeds the auto-approval limit of {s.auto_approve_limit:,.0f}")
    if confidence < s.min_extraction_confidence:
        reasons.append(f"Extraction confidence {confidence:.0%} is below {s.min_extraction_confidence:.0%}")
    return reasons


def legacy_approval_denied(role: UserRole, total: Decimal | None, s: Settings) -> bool:
    limit = None if role is UserRole.ADMIN else s.approver_limit if role is UserRole.APPROVER else Decimal(0)
    return limit is not None and (total or Decimal(0)) > limit


def test_default_policy_compiles() -> None:
    policy = load_policy()
    assert policy.filename == str(DEFAULT_POLICY_FILE)
    assert policy.rule_names("checks") == []
    assert policy.rule_names("routing") == [
        "failed_checks",
        "check_warnings",
        "unusual_for_vendor",
        "above_auto_approval_limit",
        "low_extraction_confidence",
    ]
    assert policy.rule_names("approval") == ["above_approver_limit"]


def test_default_routing_matches_the_hard_coded_policy(settings: Settings) -> None:
    rng = random.Random(7)
    policy = load_policy()
    statuses = list(CheckStatus)
    for trial in range(1500):
        checks = [
            InvoiceCheck(code=f"C{i}", status=rng.choice(statuses), message=f"check {i} of trial {trial}")
            for i in range(rng.randint(0, 4))
        ]
        score = rng.choice([None, 0.5, rng.random(), rng.random()])
        total = rng.choice([None, Decimal("250000.00"), Decimal(rng.randint(0, 50_000_000)) / 100])
        confidence = rng.choice([0.8, rng.random(), 0.5 + rng.random() / 2])
        invoice = Invoice(
            currency="INR",
            total_amount=total,
            anomaly_score=score,
            extraction_confidence=confidence,
            checks=checks,
        )
        decision = evaluate_policy(policy, invoice_inputs(invoice, settings, vendor=None))
        expected = legacy_routing_reasons(checks, score, total, confidence, settings)
        assert decision.reasons == expected, (score, total, confidence)
        assert decision.auto_approve is (not expected)


@pytest.mark.parametrize("role", [UserRole.APPROVER, UserRole.ADMIN])
@pytest.mark.parametrize("total", [None, Decimal("0"), Decimal("999999.99"), Decimal("1000000"), Decimal("1000000.01")])
def test_default_approval_matches_the_hard_coded_limits(settings: Settings, role: UserRole, total: Decimal) -> None:
    user = User(email="u@example.test", full_name="U", role=role, password_hash="x")
    invoice = Invoice(currency="INR", total_amount=total)
    denial = approval_denial(load_policy(), invoice_inputs(invoice, settings, vendor=None), user)
    assert (denial is not None) is legacy_approval_denied(role, total, settings)
    if denial is not None:
        assert denial.message == "Invoices above 1,000,000 need an administrator's approval"


# --- Custom rules, end to end -----------------------------------------------------------------------

CUSTOM = """
policy checks

rule kaveri_spend_watch
  when contains(vendor.name ?? "", "kaveri") and invoice.total > 50000
  warn "Kaveri invoices above 50,000 are being sampled this quarter ({invoice.total:,.2f})"

rule unmatched_lines
  for line in invoice.lines
  when line.po_item is null
  fail "Line {line.number} ('{line.description}') isn't on the purchase order"

policy routing

rule failed_checks
  for check in checks
  when check.status != "pass"
  review check.message

policy approval

rule price_variance_needs_admin
  when approver.role != "admin" and any(c in checks: c.code == "PRICE_MATCH" and c.status == "fail")
  deny "Price variances can only be approved by an administrator"
"""


@pytest.fixture
def custom_policy(tmp_path: Path, settings: Settings, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "custom.rules"
    path.write_text(CUSTOM, encoding="utf-8")
    monkeypatch.setattr(settings, "policy_file", path)
    return path


@pytest.fixture
def custom_worker(services: PipelineServices, custom_policy: Path) -> Worker:
    custom = dataclasses.replace(services, policy=load_policy(custom_policy))
    return Worker(get_session_factory(), custom, worker_id="custom-policy-worker")


def test_custom_checks_are_recorded_and_route_to_review(
    client: TestClient, auth, vendors, custom_worker: Worker, custom_policy: Path, db: Session
) -> None:
    invoice_id = upload(client, auth["clerk"], kaveri_invoice())
    custom_worker.drain()

    invoice = detail(client, auth["viewer"], invoice_id)
    assert invoice["status"] == "needs_review"
    custom = [c for c in invoice["checks"] if c["code"] == "KAVERI_SPEND_WATCH"]
    assert [(c["status"], c["message"]) for c in custom] == [
        ("warn", "Kaveri invoices above 50,000 are being sampled this quarter (96,170.00)")
    ]
    assert custom[0]["details"] == {
        "policy_rule": "kaveri_spend_watch",
        "policy_version": load_policy(custom_policy).version,
    }
    assert invoice["review_reasons"] == [custom[0]["message"]]

    routed = db.scalars(select(AuditEvent).where(AuditEvent.action == "routed_to_review")).one()
    assert routed.details is not None
    assert routed.details["warnings"] == ["KAVERI_SPEND_WATCH"]
    assert routed.details["policy_version"] == load_policy(custom_policy).version


def test_custom_approval_rules_are_enforced(client: TestClient, auth, vendors, custom_worker: Worker) -> None:
    lines = [Line("Hydraulic hose assembly 3/4 in", Decimal(40), Decimal("1595.00"), "4009")]
    invoice_id = upload(client, auth["approver2"], kaveri_invoice(lines=lines))
    custom_worker.drain()

    denied = client.post(f"/api/v1/invoices/{invoice_id}/approve", json={}, headers=auth["approver"])
    assert denied.status_code == 403
    assert denied.json()["detail"] == "Price variances can only be approved by an administrator"
    assert denied.json()["extra"] == {"rule": "price_variance_needs_admin"}

    approved = client.post(f"/api/v1/invoices/{invoice_id}/approve", json={}, headers=auth["admin"])
    assert approved.status_code == 200


def test_policy_rules_cannot_override_segregation_of_duties(
    client: TestClient, auth, vendors, custom_worker: Worker
) -> None:
    lines = [Line("Hydraulic hose assembly 3/4 in", Decimal(40), Decimal("1595.00"), "4009")]
    invoice_id = upload(client, auth["admin"], kaveri_invoice(lines=lines))
    custom_worker.drain()
    response = client.post(f"/api/v1/invoices/{invoice_id}/approve", json={}, headers=auth["admin"])
    assert response.status_code == 403
    assert "Segregation of duties" in response.json()["detail"]


# --- Loading -----------------------------------------------------------------------------------------


def test_check_policy_command(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    good = tmp_path / "good.rules"
    good.write_text(CUSTOM, encoding="utf-8")
    cli(["check-policy", str(good)])
    assert "OK" in capsys.readouterr().out

    bad = tmp_path / "bad.rules"
    bad.write_text(CUSTOM.replace("invoice.total > 50000", "invoice.totl > 50000"), encoding="utf-8")
    with pytest.raises(SystemExit) as exited:
        cli(["check-policy", str(bad)])
    assert "invoice has no field 'totl'; did you mean 'total'?" in str(exited.value.code)

    with pytest.raises(SystemExit, match="Cannot read"):
        cli(["check-policy", str(tmp_path / "missing.rules")])


def test_the_api_refuses_to_start_with_a_broken_policy(tmp_path: Path, settings: Settings) -> None:
    from app.main import create_app

    broken = tmp_path / "broken.rules"
    broken.write_text("policy routing\nrule r when invoice.total > 'x' review 'x'\n", encoding="utf-8")
    app = create_app(settings.model_copy(update={"policy_file": broken}))
    with pytest.raises(PolicyError, match="missing 'policy approval'"), TestClient(app):
        pass
