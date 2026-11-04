"""The ERP boundary: the domain types the pipeline works with, the `Erp` protocol, and a resilient HTTP
base with timeouts, metrics and retries. The client for ERPNext, the platform's ERP, is in erpnext.py."""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Protocol

import httpx

from app.config import Settings
from app.observability import ERP_REQUESTS, get_logger

log = get_logger(__name__)


class ErpError(Exception):
    pass


class ErpUnavailableError(ErpError):
    """Network failure, timeout, 5xx or 429: safe to retry later."""


class ErpRejectedError(ErpError):
    """The ERP refused the request for a business reason (4xx). Retrying will not help."""

    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(f"ERP rejected request ({status_code}): {detail}")
        self.status_code = status_code
        self.detail = detail


@dataclass(frozen=True, slots=True)
class Supplier:
    erp_id: str
    name: str
    tax_id: str | None
    city: str | None
    currency: str
    payment_terms_days: int
    street: str | None = None
    postal_code: str | None = None
    region: str | None = None
    bank_account: str | None = None


@dataclass(frozen=True, slots=True)
class PurchaseOrderItem:
    item: str
    description: str
    quantity: Decimal
    unit: str
    net_price: Decimal
    received_quantity: Decimal
    invoiced_quantity: Decimal

    @property
    def open_quantity(self) -> Decimal:
        """Quantity received but not yet invoiced - the ceiling for a 3-way match."""
        return self.received_quantity - self.invoiced_quantity


@dataclass(frozen=True, slots=True)
class PurchaseOrder:
    number: str
    supplier_id: str
    currency: str
    order_date: date | None
    items: tuple[PurchaseOrderItem, ...]


@dataclass(frozen=True, slots=True)
class PostingResult:
    document_number: str
    fiscal_year: str


@dataclass(frozen=True, slots=True)
class Company:
    """The buying company: who the invoices are addressed to."""

    name: str
    tax_id: str | None
    currency: str
    address: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class InvoiceLine:
    po_item: str  # the purchase order line this invoice line was matched to
    quantity: Decimal
    amount: Decimal


@dataclass(frozen=True, slots=True)
class SupplierInvoice:
    """An approved invoice, as it is posted to the ERP."""

    supplier_id: str
    invoice_number: str | None
    po_number: str | None
    invoice_date: date | None
    currency: str
    gross_amount: Decimal
    lines: tuple[InvoiceLine, ...]


class Erp(Protocol):
    def list_suppliers(self) -> list[Supplier]: ...
    def get_supplier(self, erp_id: str) -> Supplier | None: ...
    def get_company(self) -> Company: ...
    def list_purchase_orders(self, supplier_id: str | None = None) -> list[PurchaseOrder]: ...
    def get_purchase_order(self, number: str) -> PurchaseOrder | None: ...
    def post_supplier_invoice(self, idempotency_key: str, invoice: SupplierInvoice) -> PostingResult: ...
    def ping(self) -> None: ...
    def close(self) -> None: ...


class HttpErp:
    """HTTP plumbing shared by the ERP clients: timeouts, metrics and quick retries."""

    def __init__(
        self,
        base_url: str,
        headers: dict[str, str],
        timeout: float = 10.0,
        transport: httpx.BaseTransport | None = None,
        attempts: int = 3,
        backoff_seconds: float = 0.5,
    ) -> None:
        self.attempts = attempts
        self.backoff_seconds = backoff_seconds
        self._http = httpx.Client(
            base_url=base_url.rstrip("/"),
            headers={"Accept": "application/json", **headers},
            timeout=httpx.Timeout(timeout, connect=min(timeout, 5.0)),
            transport=transport,
        )

    def close(self) -> None:
        self._http.close()

    def _call(self, operation: str, send: Callable[[], httpx.Response]) -> httpx.Response:
        """Send with a few quick retries for transient failures. Longer outages surface as
        ErpUnavailableError and are retried by the job queue with exponential backoff."""
        for attempt in range(1, self.attempts + 1):
            try:
                return self._send_once(operation, send)
            except ErpUnavailableError:
                if attempt == self.attempts:
                    raise
                time.sleep(self.backoff_seconds * 2 ** (attempt - 1))
        raise AssertionError("unreachable")

    def _send_once(self, operation: str, send: Callable[[], httpx.Response]) -> httpx.Response:
        try:
            response = send()
        except httpx.TransportError as exc:
            ERP_REQUESTS.labels(operation, "unavailable").inc()
            raise ErpUnavailableError(f"ERP unreachable during {operation}: {exc}") from exc
        if response.status_code >= 500 or response.status_code == 429:
            ERP_REQUESTS.labels(operation, "unavailable").inc()
            raise ErpUnavailableError(f"ERP returned {response.status_code} during {operation}")
        ERP_REQUESTS.labels(operation, "ok" if response.is_success else f"http_{response.status_code}").inc()
        return response

    @staticmethod
    def _detail(response: httpx.Response) -> str:
        try:
            return str(response.json().get("detail", response.text))
        except ValueError:
            return response.text


def build_erp_client(settings: Settings) -> Erp:
    from app.services.erpnext import ErpNextClient  # erpnext.py builds on this module

    return ErpNextClient.from_settings(settings)
