from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from erp_mock import main

HEADERS = {"X-API-Key": "dev-erp-key"}


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setattr(main, "store", main.ErpStore(json.loads(main.SEED_FILE.read_text(encoding="utf-8"))))
    return TestClient(main.app)


def _invoice(**overrides: object) -> dict[str, object]:
    body: dict[str, object] = {
        "SupplierInvoiceIDByInvcgParty": "KIC/26-27/0999",
        "Supplier": "100010",
        "PurchaseOrder": "4500012101",
        "DocumentDate": "2026-10-20",
        "InvoiceGrossAmount": "68440.00",
        "DocumentCurrency": "INR",
        "Items": [{"PurchaseOrderItem": "10", "Quantity": "40", "Amount": "58000.00"}],
    }
    body.update(overrides)
    return body


def test_requires_api_key(client: TestClient) -> None:
    assert client.get("/api/suppliers").status_code == 401


def test_lists_suppliers_and_purchase_orders(client: TestClient) -> None:
    suppliers = client.get("/api/suppliers", headers=HEADERS).json()["value"]
    assert {s["Supplier"] for s in suppliers} >= {"100010", "100017"}
    po = client.get("/api/purchase-orders/4500012101", headers=HEADERS).json()
    assert po["Supplier"] == "100010"
    assert po["Items"][0]["InvoicedQuantity"] == "0"
    assert client.get("/api/purchase-orders/999", headers=HEADERS).status_code == 404


def test_posting_is_idempotent_and_updates_invoiced_quantity(client: TestClient) -> None:
    headers = {**HEADERS, "Idempotency-Key": "invoice-0001"}
    first = client.post("/api/supplier-invoices", json=_invoice(), headers=headers)
    again = client.post("/api/supplier-invoices", json=_invoice(), headers=headers)
    assert first.status_code == 201
    assert again.status_code == 200
    assert first.json()["SupplierInvoice"] == again.json()["SupplierInvoice"]

    po = client.get("/api/purchase-orders/4500012101", headers=HEADERS).json()
    assert po["Items"][0]["InvoicedQuantity"] == "40"


def test_rejects_quantity_above_goods_receipt(client: TestClient) -> None:
    body = _invoice(
        PurchaseOrder="4500012105",
        Supplier="100012",
        Items=[{"PurchaseOrderItem": "10", "Quantity": "6", "Amount": "168000"}],
    )
    response = client.post("/api/supplier-invoices", json=body, headers={**HEADERS, "Idempotency-Key": "k-12345678"})
    assert response.status_code == 409


def test_rejects_duplicate_supplier_invoice_number(client: TestClient) -> None:
    client.post("/api/supplier-invoices", json=_invoice(), headers={**HEADERS, "Idempotency-Key": "first-key"})
    duplicate = _invoice(Items=[])
    response = client.post(
        "/api/supplier-invoices", json=duplicate, headers={**HEADERS, "Idempotency-Key": "second-key"}
    )
    assert response.status_code == 409


def test_health_and_company(client: TestClient) -> None:
    assert client.get("/health").json() == {"status": "ok"}
    assert client.get("/api/company", headers=HEADERS).json()["CompanyCode"]


def test_supplier_lookup(client: TestClient) -> None:
    assert client.get("/api/suppliers/100010", headers=HEADERS).json()["Supplier"] == "100010"
    assert client.get("/api/suppliers/999999", headers=HEADERS).status_code == 404


def test_purchase_orders_can_be_filtered_by_supplier(client: TestClient) -> None:
    orders = client.get("/api/purchase-orders", params={"supplier": "100010"}, headers=HEADERS).json()["value"]
    assert orders
    assert {po["Supplier"] for po in orders} == {"100010"}
    everything = client.get("/api/purchase-orders", headers=HEADERS).json()["value"]
    assert len(everything) > len(orders)


@pytest.mark.parametrize(
    ("overrides", "detail"),
    [
        ({"Supplier": "999999"}, "Supplier 999999 unknown"),
        ({"PurchaseOrder": "4599999999"}, "Purchase order not found"),
        ({"Items": [{"PurchaseOrderItem": "990", "Quantity": "1", "Amount": "1"}]}, "PO item 990 not found"),
    ],
)
def test_rejects_invoices_that_do_not_match_the_erp(
    client: TestClient, overrides: dict[str, object], detail: str
) -> None:
    response = client.post(
        "/api/supplier-invoices", json=_invoice(**overrides), headers={**HEADERS, "Idempotency-Key": "bad-invoice"}
    )
    assert response.status_code == 422
    assert response.json()["detail"] == detail


def test_invoice_without_a_purchase_order_is_posted(client: TestClient) -> None:
    body = _invoice(PurchaseOrder=None, Items=[])
    response = client.post("/api/supplier-invoices", json=body, headers={**HEADERS, "Idempotency-Key": "non-po-001"})
    assert response.status_code == 201
    assert response.json()["Status"] == "posted"


def test_injected_failures_return_503(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(main, "FAILURE_RATE", 1.0)
    assert client.get("/api/suppliers", headers=HEADERS).status_code == 503
    assert client.get("/health").status_code == 200  # only the API is affected
