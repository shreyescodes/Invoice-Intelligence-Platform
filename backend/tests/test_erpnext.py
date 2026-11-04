"""ErpNextClient against the fake ERPNext in tests/fakes.py. The same client is exercised against a
real ERPNext site in tests/integration/test_erpnext_live.py."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from app.config import Settings
from app.services.erp import ErpRejectedError, ErpUnavailableError, InvoiceLine, SupplierInvoice
from app.services.erpnext import ErpNextClient
from tests.fakes import API_KEY, API_SECRET, FakeErpNext, row_name

PO = "4500012101"
HOSE = row_name(PO, "10")


@pytest.fixture
def fake() -> FakeErpNext:
    return FakeErpNext()


@pytest.fixture
def client(fake: FakeErpNext) -> ErpNextClient:
    return ErpNextClient(
        "http://erpnext.test",
        API_KEY,
        API_SECRET,
        tax_account="Input GST - AMI",
        transport=fake.transport,
        backoff_seconds=0,
    )


def supplier_invoice(supplier: str = "100010", po_item: str = HOSE, quantity: int = 40) -> SupplierInvoice:
    return SupplierInvoice(
        supplier_id=supplier,
        invoice_number="KIC/26-27/0412",
        po_number=PO,
        invoice_date=date(2026, 10, 25),
        currency="INR",
        gross_amount=Decimal("68440.00"),
        lines=(InvoiceLine(po_item=po_item, quantity=Decimal(quantity), amount=Decimal("58000.00")),),
    )


def test_suppliers_map_tax_id_address_and_payment_terms(client: ErpNextClient) -> None:
    suppliers = {s.erp_id: s for s in client.list_suppliers()}
    assert sorted(suppliers) == [f"1000{n}" for n in range(10, 18)]
    kaveri = suppliers["100010"]
    assert (kaveri.name, kaveri.tax_id) == ("Kaveri Industrial Components Ltd", "29AABCK4321P1Z9")
    assert (kaveri.city, kaveri.postal_code, kaveri.region) == ("Bengaluru", "560058", "Karnataka")
    assert kaveri.currency == "INR"
    assert kaveri.payment_terms_days == 45
    assert client.get_supplier("100012").payment_terms_days == 15  # type: ignore[union-attr]
    assert client.get_supplier("999999") is None


def test_company(client: ErpNextClient) -> None:
    company = client.get_company()
    assert (company.name, company.tax_id, company.currency) == (
        "Acme Manufacturing India Pvt Ltd",
        "29AAACA4821K1Z6",
        "INR",
    )
    assert company.address == ("Plot 18, KIADB Industrial Area", "Doddaballapur, Bengaluru 561203", "Karnataka, India")


def test_company_address_is_optional(client: ErpNextClient, fake: FakeErpNext) -> None:
    fake.company_addresses.clear()
    assert client.get_company().address == ()


def test_purchase_order_carries_received_and_invoiced_quantities(client: ErpNextClient, fake: FakeErpNext) -> None:
    fake.po_line(PO, 1)["received_qty"] = 6.0
    po = client.get_purchase_order(PO)
    assert po is not None
    assert (po.supplier_id, po.currency) == ("100010", "INR")
    hose, sensor = po.items
    assert (hose.item, hose.description, hose.net_price, hose.received_quantity, hose.invoiced_quantity) == (
        HOSE,
        "Hydraulic hose assembly 3/4 in",
        Decimal("1450.0"),
        Decimal("40.0"),
        Decimal(0),
    )
    assert sensor.open_quantity == Decimal("6.0")
    assert [p.number for p in client.list_purchase_orders("100010")] == [PO, "4500012109"]
    assert client.get_purchase_order("4599999999") is None


def test_posting_submits_a_purchase_invoice_linked_to_the_po(client: ErpNextClient, fake: FakeErpNext) -> None:
    result = client.post_supplier_invoice("6b1c", supplier_invoice())
    assert (result.document_number, result.fiscal_year) == ("ACC-PINV-2026-00001", "2026-2027")
    [invoice] = fake.submitted()
    assert (invoice["supplier"], invoice["bill_no"], invoice["bill_date"]) == ("100010", "KIC/26-27/0412", "2026-10-25")
    assert "iip:6b1c" in invoice["remarks"]
    assert invoice["items"] == [
        {
            "item_code": "HYDRAULIC-HOSE-ASSEMBLY-3-4-IN",
            "qty": 40.0,
            "rate": 1450.0,
            "uom": "EA",
            "conversion_factor": 1.0,
            "purchase_order": PO,
            "po_detail": HOSE,
        }
    ]
    assert invoice["taxes"][0] == {
        "charge_type": "Actual",
        "account_head": "Input GST - AMI",
        "description": "Tax as invoiced",
        "tax_amount": 10440.0,
        "category": "Total",
        "add_deduct_tax": "Add",
    }
    assert client.get_purchase_order(PO).items[0].invoiced_quantity == Decimal("40.0")  # type: ignore[union-attr]


def test_posting_is_idempotent_on_the_key(client: ErpNextClient, fake: FakeErpNext) -> None:
    first = client.post_supplier_invoice("6b1c", supplier_invoice())
    again = client.post_supplier_invoice("6b1c", supplier_invoice())
    assert again.document_number == first.document_number
    assert len(fake.invoices) == 1
    assert sum(r.method == "POST" for r in fake.requests) == 1


def test_validation_errors_are_business_rejections_with_frappes_message(client: ErpNextClient) -> None:
    with pytest.raises(ErpRejectedError) as excinfo:
        client.post_supplier_invoice("7d2e", supplier_invoice(supplier="Nobody"))
    assert excinfo.value.status_code == 417
    assert excinfo.value.detail == "Could not find Supplier: Nobody"


def test_over_billing_is_refused(client: ErpNextClient, fake: FakeErpNext) -> None:
    fake.bill_elsewhere(PO, 0, 40)
    with pytest.raises(ErpRejectedError, match="Cannot overbill"):
        client.post_supplier_invoice("9a4b", supplier_invoice())


def test_unknown_po_line_is_rejected_before_anything_is_sent(client: ErpNextClient, fake: FakeErpNext) -> None:
    with pytest.raises(ErpRejectedError, match="no item row-missing"):
        client.post_supplier_invoice("8e3f", supplier_invoice(po_item="row-missing"))
    assert not fake.invoices


def test_outages_are_retryable(client: ErpNextClient, fake: FakeErpNext) -> None:
    fake.unavailable = 2  # the client's own retries absorb these
    assert client.get_company().name == "Acme Manufacturing India Pvt Ltd"
    fake.down = True
    with pytest.raises(ErpUnavailableError, match="ERP unreachable"):
        client.ping()


def test_production_refuses_the_local_erp_secret() -> None:
    with pytest.raises(ValueError, match="ERP_API_SECRET"):
        Settings(environment="production", jwt_secret="x" * 40, erp_api_secret="iip-local-api-secret-change-me")  # type: ignore[arg-type]
