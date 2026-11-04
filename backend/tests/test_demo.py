"""The demo scenarios, built from ERPNext purchase orders: each one must contain the mistake it is meant
to show, or the demo quietly auto-approves an invoice that should have been stopped."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from app.config import Settings
from app.demo.invoice_pdf import Line
from app.demo.seed import SCENARIOS, Scenario, SeedReport, render_scenarios
from app.services.erpnext import ErpNextClient
from app.services.extraction import build_extractor
from tests.fakes import API_KEY, API_SECRET, FakeErpNext


@pytest.fixture(scope="module")
def lines() -> dict[str, list[Line]]:
    erp = ErpNextClient(
        "http://erpnext.test", API_KEY, API_SECRET, tax_account="Input GST - AMI", transport=FakeErpNext().transport
    )

    def build(scenario: Scenario) -> list[Line]:
        po = erp.get_purchase_order(scenario.po_number) if scenario.po_number else None
        return scenario.build_lines(po)

    return {scenario.slug: build(scenario) for scenario in SCENARIOS}


def quantities(lines: list[Line]) -> list[Decimal]:
    return [line.quantity for line in lines]


def test_every_scenario_finds_its_purchase_order(lines: dict[str, list[Line]]) -> None:
    assert all(lines.values())


def test_clean_invoices_bill_exactly_what_was_received(lines: dict[str, list[Line]]) -> None:
    assert quantities(lines["kaveri-clean"]) == [Decimal(40), Decimal(10)]
    assert [line.unit_price for line in lines["kaveri-clean"]] == [Decimal("1450"), Decimal("2350")]


def test_short_receipt_bills_more_trips_than_were_received(lines: dict[str, list[Line]]) -> None:
    # PO 4500012105: 6 trips ordered, 4 received. The invoice bills all 6 on both lines.
    assert quantities(lines["ganesh-short-receipt"]) == [Decimal(6), Decimal(6)]


def test_price_variance_raises_the_first_line_only(lines: dict[str, list[Line]]) -> None:
    laptops, docks = lines["vertex-price-variance"]
    assert laptops.unit_price == Decimal("103600.00")  # PO price 92,500: 12% above
    assert docks.unit_price == Decimal("11200")


def test_duplicate_keeps_its_own_quantities(lines: dict[str, list[Line]]) -> None:
    assert quantities(lines["saffron-duplicate"]) == [Decimal(1050), Decimal(850)]


def test_rendered_invoices_extract_with_the_right_vendor() -> None:
    """Render the demo invoices from ERPNext data, as `iip seed` does, and read them back: each must be
    attributed to its own vendor, not to a line item or to the buyer."""
    fake = FakeErpNext()
    erp = ErpNextClient(
        "http://erpnext.test", API_KEY, API_SECRET, tax_account="Input GST - AMI", transport=fake.transport
    )
    documents = dict(render_scenarios(erp, SeedReport(duplicate_numbers={"100015": "SCC-1418"}), date(2026, 11, 4)))
    extractor = build_extractor(Settings(), None)
    for number, scenario in enumerate(SCENARIOS, start=1):
        if scenario.supplier_id is None:
            continue
        name = next(n for n in documents if n.startswith(f"{number:02d}-"))
        extracted = extractor.extract(documents[name], "application/pdf")
        supplier = fake.suppliers[scenario.supplier_id]
        assert (extracted.vendor_name or "").lower() == supplier["supplier_name"].lower(), name
        assert extracted.vendor_tax_id == supplier["tax_id"], name
