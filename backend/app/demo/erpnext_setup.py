"""Prepare an ERPNext site for the platform: `iip erpnext-setup`.

Turns a freshly created ERPNext site into the demo company's ERP, using the master data in
demo_company.json, which `iip seed` and the sample invoices are written against:

1. completes the setup wizard for Acme Manufacturing India (INR, Indian fiscal years);
2. creates an integration user for the platform, with only the buying and accounting roles it needs,
   and gives it the API key and secret the platform is configured with;
3. adds document naming rules so suppliers are numbered 100010, 100011, ... and purchase orders
   4500012101, 4500012102, ..., the numbers the demo invoices refer to;
4. books the 8 suppliers (with GSTIN, address and payment terms), their items, and the 10 submitted
   purchase orders with goods receipts, dated relative to today.

Every step checks what is already there first, so running it again is safe. Meant for a local or demo
site: it signs in as Administrator with the given password.
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx

from app.db import utcnow

DATA_FILE = Path(__file__).with_name("demo_company.json")
COMPANY_ABBR = "AMI"
TAX_ACCOUNT_NAME = "Input GST"
INTEGRATION_USER = "invoice-platform@erp.local"
INTEGRATION_ROLES = ("Purchase User", "Accounts User", "Stock User")
SUPPLIER_GROUP = "Demo vendors"
ITEM_GROUP = "Demo purchases"


class SetupError(Exception):
    pass


# --- What to create (pure, so it can be tested without an ERPNext site) --------------------------------


@dataclass(frozen=True, slots=True)
class PlannedLine:
    item_code: str
    description: str
    unit: str
    ordered: Decimal
    received: Decimal
    rate: Decimal


@dataclass(frozen=True, slots=True)
class PlannedOrder:
    number: str
    supplier: str
    order_date: date
    receipt_date: date
    lines: tuple[PlannedLine, ...]


def item_code(description: str) -> str:
    """A stable, URL-safe item code: 'A4 copier paper 75 gsm (ream)' -> 'A4-COPIER-PAPER-75-GSM-REAM'."""
    return re.sub(r"[^A-Z0-9]+", "-", description.upper()).strip("-")[:60]


def fiscal_year(day: date) -> tuple[date, date]:
    """Indian fiscal year (April to March) containing `day`."""
    start = date(day.year if day.month >= 4 else day.year - 1, 4, 1)
    return start, date(start.year + 1, 3, 31)


def plan_orders(data: dict[str, Any], today: date) -> list[PlannedOrder]:
    """The demo purchase orders, moved in time so the newest is two weeks old, keeping their spacing.
    Goods arrive five days after ordering (but never in the future)."""
    orders = data["purchase_orders"]
    newest = max(date.fromisoformat(po["order_date"]) for po in orders)
    shift = (today - timedelta(days=14)) - newest
    planned = []
    for po in orders:
        ordered_on = date.fromisoformat(po["order_date"]) + shift
        planned.append(
            PlannedOrder(
                number=po["number"],
                supplier=po["supplier"],
                order_date=ordered_on,
                receipt_date=min(ordered_on + timedelta(days=5), today - timedelta(days=1)),
                lines=tuple(
                    PlannedLine(
                        item_code=item_code(line["description"]),
                        description=line["description"],
                        unit=line["unit"],
                        ordered=Decimal(line["quantity"]),
                        received=Decimal(line["received"]),
                        rate=Decimal(line["price"]),
                    )
                    for line in po["lines"]
                ),
            )
        )
    return sorted(planned, key=lambda po: po.number)


def naming_rule(numbers: list[str]) -> tuple[str, int, int]:
    """(prefix, digits, counter) of a Document Naming Rule whose next names are exactly `numbers`."""
    ordered = sorted(numbers)
    for digits in (2, 3, 4):
        prefix, first = ordered[0][:-digits], int(ordered[0][-digits:])
        if [f"{prefix}{n:0{digits}d}" for n in range(first, first + len(ordered))] == ordered:
            return prefix, digits, first - 1
    raise SetupError(f"{ordered} is not a consecutive series")


# --- Talking to ERPNext --------------------------------------------------------------------------------


class Site:
    def __init__(self, url: str, transport: httpx.BaseTransport | None = None) -> None:
        self.http = httpx.Client(base_url=url.rstrip("/"), timeout=300, transport=transport)

    def _ok(self, response: httpx.Response) -> dict[str, Any]:
        if not response.is_success:
            raise SetupError(
                f"{response.request.method} {response.request.url} -> {response.status_code}: {response.text[:2000]}"
            )
        return dict(response.json())

    def wait(self, timeout: float = 900, log: Any = print) -> None:
        deadline = time.monotonic() + timeout
        announced = False
        while time.monotonic() < deadline:
            try:
                if self.http.get("/api/method/ping").json().get("message") == "pong":
                    return
            except (httpx.HTTPError, ValueError):
                pass
            if not announced:
                log("Waiting for ERPNext to answer (the first start builds the site and takes a few minutes)...")
                announced = True
            time.sleep(5)
        raise SetupError(f"ERPNext at {self.http.base_url} did not answer within {timeout:.0f} s")

    def login(self, password: str) -> None:
        self._ok(self.http.post("/api/method/login", json={"usr": "Administrator", "pwd": password}))

    def call(self, method: str, **data: Any) -> Any:
        return self._ok(self.http.post(f"/api/method/{method}", json=data)).get("message")

    def get(self, doctype: str, name: str) -> dict[str, Any] | None:
        response = self.http.get(f"/api/resource/{quote(doctype)}/{quote(name, safe='')}")
        if response.status_code == 404:
            return None
        return dict(self._ok(response)["data"])

    def find(self, doctype: str, filters: list[list[Any]]) -> str | None:
        params = {"filters": json.dumps(filters), "limit_page_length": "1"}
        rows = self._ok(self.http.get(f"/api/resource/{quote(doctype)}", params=params))["data"]
        return str(rows[0]["name"]) if rows else None

    def insert(self, doctype: str, doc: dict[str, Any]) -> dict[str, Any]:
        return dict(self._ok(self.http.post(f"/api/resource/{quote(doctype)}", json=doc))["data"])

    def update(self, doctype: str, name: str, values: dict[str, Any]) -> None:
        self._ok(self.http.put(f"/api/resource/{quote(doctype)}/{quote(name, safe='')}", json=values))

    def ensure(self, doctype: str, name: str, doc: dict[str, Any]) -> str:
        """Create a record named `name` unless it exists."""
        if self.get(doctype, name) is None:
            self.insert(doctype, doc)
        return name


@dataclass(frozen=True, slots=True)
class SetupResult:
    company: str
    tax_account: str
    suppliers: int
    purchase_orders: int


def setup(
    url: str,
    admin_password: str,
    api_key: str,
    api_secret: str,
    *,
    today: date | None = None,
    transport: httpx.BaseTransport | None = None,
    log: Any = print,
) -> SetupResult:
    data = json.loads(DATA_FILE.read_text(encoding="utf-8"))
    today = today or utcnow().date()
    company = data["company"]["name"]
    site = Site(url, transport)
    site.wait(log=log)
    site.login(admin_password)

    # 1. Company, chart of accounts and fiscal years.
    if site.get("Company", company) is None:
        log(f"Running the setup wizard for {company}...")
        fy_start, fy_end = fiscal_year(today)
        site.call(
            "frappe.desk.page.setup_wizard.setup_wizard.setup_complete",
            args={
                "language": "English",
                "country": "India",
                "timezone": "Asia/Kolkata",
                "currency": "INR",
                "company_name": company,
                "company_abbr": COMPANY_ABBR,
                "chart_of_accounts": "Standard",
                "fy_start_date": fy_start.isoformat(),
                "fy_end_date": fy_end.isoformat(),
            },
        )
    site.update("Company", company, {"tax_id": data["company"]["tax_id"]})
    address = data["company"]["address"]
    if site.find("Address", [["address_title", "=", company], ["is_your_company_address", "=", 1]]) is None:
        site.insert(
            "Address",
            {
                "address_title": company,
                "address_type": "Billing",
                "address_line1": address["line1"],
                "address_line2": address["line2"],
                "city": address["city"],
                "state": address["region"],
                "pincode": address["postal_code"],
                "country": address["country"],
                "is_your_company_address": 1,
                "is_primary_address": 1,
                "links": [{"link_doctype": "Company", "link_name": company}],
            },
        )
    orders = plan_orders(data, today)
    for start, end in {fiscal_year(day) for po in orders for day in (po.order_date, po.receipt_date)}:
        if site.find("Fiscal Year", [["year_start_date", "=", start.isoformat()]]) is None:
            site.insert(
                "Fiscal Year",
                {
                    "year": f"{start.year}-{end.year}",
                    "year_start_date": start.isoformat(),
                    "year_end_date": end.isoformat(),
                },
            )

    tax_account = f"{TAX_ACCOUNT_NAME} - {COMPANY_ABBR}"
    if site.get("Account", tax_account) is None:
        duties = site.find("Account", [["company", "=", company], ["account_name", "=", "Duties and Taxes"]])
        if duties is None:
            raise SetupError("the chart of accounts has no 'Duties and Taxes' group")
        site.insert(
            "Account",
            {"account_name": TAX_ACCOUNT_NAME, "parent_account": duties, "company": company, "account_type": "Tax"},
        )
    warehouse = site.find("Warehouse", [["company", "=", company], ["warehouse_name", "=", "Stores"]])
    if warehouse is None:
        raise SetupError("the company has no 'Stores' warehouse")

    # 2. The platform's integration user and its API credentials.
    if site.get("User", INTEGRATION_USER) is None:
        log(f"Creating the integration user {INTEGRATION_USER}...")
        site.insert(
            "User",
            {
                "email": INTEGRATION_USER,
                "first_name": "Invoice Intelligence Platform",
                "user_type": "System User",
                "send_welcome_email": 0,
                "roles": [{"role": role} for role in INTEGRATION_ROLES],
            },
        )
    site.update("User", INTEGRATION_USER, {"api_key": api_key, "api_secret": api_secret})

    # 3. Number suppliers and purchase orders the way the demo invoices refer to them.
    suppliers = data["suppliers"]
    for doctype, numbers in (
        ("Supplier", [s["number"] for s in suppliers]),
        ("Purchase Order", [po.number for po in orders]),
    ):
        if site.find("Document Naming Rule", [["document_type", "=", doctype]]) is None:
            prefix, digits, counter = naming_rule(numbers)
            site.insert(
                "Document Naming Rule",
                {
                    "document_type": doctype,
                    "prefix": prefix,
                    "prefix_digits": digits,
                    "counter": counter,
                    "priority": 1,
                },
            )

    # 4. Master data.
    site.ensure(
        "Supplier Group",
        SUPPLIER_GROUP,
        {"supplier_group_name": SUPPLIER_GROUP, "parent_supplier_group": "All Supplier Groups"},
    )
    site.ensure("Item Group", ITEM_GROUP, {"item_group_name": ITEM_GROUP, "parent_item_group": "All Item Groups"})
    for days in sorted({int(s["payment_terms_days"]) for s in suppliers}):
        terms = {"invoice_portion": 100, "due_date_based_on": "Day(s) after invoice date", "credit_days": days}
        site.ensure("Payment Term", f"Net {days}", {"payment_term_name": f"Net {days}", **terms})
        site.ensure(
            "Payment Terms Template",
            f"Net {days}",
            {"template_name": f"Net {days}", "terms": [{"payment_term": f"Net {days}", **terms}]},
        )

    for supplier in sorted(suppliers, key=lambda s: s["number"]):
        if site.get("Supplier", supplier["number"]) is not None:
            continue
        created = site.insert(
            "Supplier",
            {
                "supplier_name": supplier["name"],
                "supplier_group": SUPPLIER_GROUP,
                "supplier_type": "Company",
                "country": "India",
                "tax_id": supplier["tax_id"],
                "payment_terms": f"Net {supplier['payment_terms_days']}",
                "default_currency": supplier["currency"],
            },
        )["name"]
        if created != supplier["number"]:
            raise SetupError(f"{supplier['name']} was numbered {created}, expected {supplier['number']}")
        address = site.insert(
            "Address",
            {
                "address_title": supplier["name"],
                "address_type": "Billing",
                "address_line1": supplier["street"],
                "city": supplier["city"],
                "state": supplier["region"],
                "pincode": supplier["postal_code"],
                "country": "India",
                "is_primary_address": 1,
                "links": [{"link_doctype": "Supplier", "link_name": created}],
            },
        )["name"]
        site.update("Supplier", created, {"supplier_primary_address": address})
        log(f"Supplier {created}: {supplier['name']}")

    for unit in sorted({line.unit for po in orders for line in po.lines}):
        site.ensure("UOM", unit, {"uom_name": unit, "must_be_whole_number": 1})
    for line in {line.item_code: line for po in orders for line in po.lines}.values():
        site.ensure(
            "Item",
            line.item_code,
            {
                "item_code": line.item_code,
                "item_name": line.description[:140],
                "description": line.description,
                "item_group": ITEM_GROUP,
                "stock_uom": line.unit,
                # Stock items, so goods receipts record received quantities for services too.
                "is_stock_item": 1,
            },
        )

    for po in orders:
        if site.get("Purchase Order", po.number) is not None:
            continue
        created_po = site.insert(
            "Purchase Order",
            {
                "supplier": po.supplier,
                "company": company,
                "transaction_date": po.order_date.isoformat(),
                "schedule_date": po.receipt_date.isoformat(),
                "set_warehouse": warehouse,
                "items": [
                    {
                        "item_code": line.item_code,
                        "description": line.description,
                        "qty": float(line.ordered),
                        "rate": float(line.rate),
                        "uom": line.unit,
                        "conversion_factor": 1,
                        "warehouse": warehouse,
                        "schedule_date": po.receipt_date.isoformat(),
                    }
                    for line in po.lines
                ],
                "docstatus": 1,
            },
        )
        if created_po["name"] != po.number:
            raise SetupError(f"purchase order was numbered {created_po['name']}, expected {po.number}")
        rows = {row["item_code"]: row["name"] for row in created_po["items"]}
        received = [line for line in po.lines if line.received > 0]
        if received:
            site.insert(
                "Purchase Receipt",
                {
                    "supplier": po.supplier,
                    "company": company,
                    "posting_date": po.receipt_date.isoformat(),
                    "set_posting_time": 1,
                    "set_warehouse": warehouse,
                    "items": [
                        {
                            "item_code": line.item_code,
                            "qty": float(line.received),
                            "received_qty": float(line.received),
                            "rate": float(line.rate),
                            "uom": line.unit,
                            "conversion_factor": 1,
                            "warehouse": warehouse,
                            "purchase_order": po.number,
                            "purchase_order_item": rows[line.item_code],
                        }
                        for line in received
                    ],
                    "docstatus": 1,
                },
            )
        log(f"Purchase order {po.number} for supplier {po.supplier}, goods received")

    return SetupResult(company, tax_account, len(suppliers), len(orders))
