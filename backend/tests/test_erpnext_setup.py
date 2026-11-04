"""`iip erpnext-setup`: the plan it books, and the whole run against an in-memory stand-in for ERPNext."""

from __future__ import annotations

import itertools
import json
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

import httpx
import pytest

from app.demo.erpnext_setup import (
    DATA_FILE,
    INTEGRATION_USER,
    SetupError,
    fiscal_year,
    item_code,
    naming_rule,
    plan_orders,
    setup,
)

TODAY = date(2026, 11, 4)
DATA = json.loads(DATA_FILE.read_text(encoding="utf-8"))


def test_demo_data_matches_the_erp_mock() -> None:
    """Both ERPs serve the same demo company, so `iip seed` works the same against either."""
    mock_seed = Path(__file__).resolve().parents[2] / "erp-mock" / "erp_mock" / "seed.json"
    assert json.loads(mock_seed.read_text(encoding="utf-8")) == DATA


def test_orders_are_dated_relative_to_today() -> None:
    orders = plan_orders(DATA, TODAY)
    assert [po.number for po in orders] == [f"45000121{n:02d}" for n in range(1, 11)]
    assert max(po.order_date for po in orders) == TODAY - timedelta(days=14)
    by_number = {po.number: po for po in orders}
    # The mock's spacing is kept: 4500012101 was ordered 28 days before 4500012110.
    assert (by_number["4500012110"].order_date - by_number["4500012101"].order_date).days == 28
    assert all(po.order_date < po.receipt_date < TODAY for po in orders)


def test_partial_goods_receipts_are_kept() -> None:
    freight = next(po for po in plan_orders(DATA, TODAY) if po.number == "4500012105")
    assert [(line.ordered, line.received) for line in freight.lines] == [
        (Decimal(6), Decimal(4)),
        (Decimal(6), Decimal(4)),
    ]


def test_receipts_never_land_in_the_future() -> None:
    soon = plan_orders(DATA, TODAY)
    assert max(po.receipt_date for po in soon) <= TODAY - timedelta(days=1)


@pytest.mark.parametrize(
    ("numbers", "rule"),
    [
        ([f"1000{n}" for n in range(10, 18)], ("1000", 2, 9)),
        ([f"45000121{n:02d}" for n in range(1, 11)], ("45000121", 2, 0)),
        (["A098", "A099", "A100"], ("A", 3, 97)),
    ],
)
def test_naming_rules_reproduce_the_mock_numbers(numbers: list[str], rule: tuple[str, int, int]) -> None:
    assert naming_rule(numbers) == rule


def test_gaps_in_the_numbering_are_refused() -> None:
    with pytest.raises(SetupError, match="consecutive"):
        naming_rule(["100010", "100012"])


def test_item_codes_are_url_safe() -> None:
    assert item_code("Laptop 14 in i7 / 16 GB / 512 GB SSD") == "LAPTOP-14-IN-I7-16-GB-512-GB-SSD"
    assert item_code("A4 copier paper 75 gsm (ream of 500)") == "A4-COPIER-PAPER-75-GSM-REAM-OF-500"


@pytest.mark.parametrize(
    ("day", "start"),
    [(date(2026, 4, 1), date(2026, 4, 1)), (date(2026, 3, 31), date(2025, 4, 1)), (date(2027, 1, 5), date(2026, 4, 1))],
)
def test_indian_fiscal_years(day: date, start: date) -> None:
    assert fiscal_year(day) == (start, date(start.year + 1, 3, 31))


# --- The whole run against a stand-in ERPNext ------------------------------------------------------------


class FakeErpNext:
    """Just enough of Frappe's REST API and naming behaviour for the setup to run end to end."""

    def __init__(self) -> None:
        self.admin_password = "admin"
        self.docs: dict[str, dict[str, dict[str, Any]]] = defaultdict(dict)
        self.inserts: list[str] = []
        self.counter = itertools.count(1)

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handle)

    def _name(self, doctype: str, doc: dict[str, Any]) -> str:
        rule = next((r for r in self.docs["Document Naming Rule"].values() if r["document_type"] == doctype), None)
        if rule is not None:
            rule["counter"] += 1
            return f"{rule['prefix']}{rule['counter']:0{rule['prefix_digits']}d}"
        by_field = {
            "Account": lambda d: f"{d['account_name']} - AMI",
            "Supplier Group": lambda d: d["supplier_group_name"],
            "Item Group": lambda d: d["item_group_name"],
            "Payment Term": lambda d: d["payment_term_name"],
            "Payment Terms Template": lambda d: d["template_name"],
            "UOM": lambda d: d["uom_name"],
            "Item": lambda d: d["item_code"],
            "User": lambda d: d["email"],
            "Fiscal Year": lambda d: d["year"],
            "Supplier": lambda d: d["supplier_name"],  # ERPNext's default: named after the supplier
        }
        namer = by_field.get(doctype)
        return namer(doc) if namer else f"{doctype.upper().replace(' ', '-')}-{next(self.counter):05d}"

    def _insert(self, doctype: str, doc: dict[str, Any]) -> dict[str, Any]:
        name = self._name(doctype, doc)
        if name in self.docs[doctype]:
            raise AssertionError(f"duplicate {doctype} {name}")
        doc = {**doc, "name": name}
        for index, row in enumerate(doc.get("items", [])):
            row.setdefault("name", f"{name}-row-{index + 1}")
        self.docs[doctype][name] = doc
        self.inserts.append(doctype)
        return doc

    def _wizard(self, args: dict[str, Any]) -> None:
        company = args["company_name"]
        self._insert("Company", {"company_name": company})
        self.docs["Company"][company] = self.docs["Company"].pop(next(iter(self.docs["Company"])))
        self.docs["Company"][company]["name"] = company
        self._insert("Account", {"account_name": "Duties and Taxes", "company": company})
        self.docs["Warehouse"]["Stores - AMI"] = {
            "name": "Stores - AMI",
            "warehouse_name": "Stores",
            "company": company,
        }
        self._insert("Fiscal Year", {"year": "wizard", "year_start_date": args["fy_start_date"]})

    @staticmethod
    def _matches(doc: dict[str, Any], filters: list[list[Any]]) -> bool:
        return all(doc.get(field) == value for field, op, value in filters if op == "=")

    def handle(self, request: httpx.Request) -> httpx.Response:
        url = urlparse(str(request.url))
        parts = [unquote(p) for p in url.path.split("/") if p]
        body = json.loads(request.content) if request.content else {}
        if parts[:2] == ["api", "method"]:
            method = parts[2]
            if method == "ping":
                return httpx.Response(200, json={"message": "pong"})
            if method == "login":
                ok = body == {"usr": "Administrator", "pwd": self.admin_password}
                return httpx.Response(200 if ok else 401, json={"message": "Logged In" if ok else "Invalid login"})
            if method.endswith("setup_complete"):
                self._wizard(body["args"])
                return httpx.Response(200, json={"message": {"status": "ok"}})
        doctype = parts[2]
        if request.method == "GET" and len(parts) == 4:
            doc = self.docs[doctype].get(parts[3])
            return httpx.Response(200, json={"data": doc}) if doc else httpx.Response(404, json={})
        if request.method == "GET":
            filters = json.loads(parse_qs(url.query)["filters"][0])
            rows = [{"name": d["name"]} for d in self.docs[doctype].values() if self._matches(d, filters)]
            return httpx.Response(200, json={"data": rows[:1]})
        if request.method == "POST":
            return httpx.Response(200, json={"data": self._insert(doctype, body)})
        if request.method == "PUT":
            self.docs[doctype][parts[3]].update(body)
            return httpx.Response(200, json={"data": self.docs[doctype][parts[3]]})
        raise AssertionError(f"unexpected {request.method} {url.path}")


def run(fake: FakeErpNext) -> Any:
    return setup(
        "http://erpnext.test",
        "admin",
        "the-key",
        "the-secret",
        today=TODAY,
        transport=fake.transport(),
        log=lambda _: None,
    )


def test_setup_books_the_demo_company_like_the_mock() -> None:
    fake = FakeErpNext()
    result = run(fake)

    assert (result.company, result.suppliers, result.purchase_orders) == ("Acme Manufacturing India Pvt Ltd", 8, 10)
    assert result.tax_account == "Input GST - AMI"
    assert fake.docs["Company"][result.company]["tax_id"] == "29AAACA4821K1Z6"
    assert sorted(fake.docs["Supplier"]) == [s["Supplier"] for s in DATA["suppliers"]]
    kaveri = fake.docs["Supplier"]["100010"]
    assert (kaveri["supplier_name"], kaveri["tax_id"], kaveri["payment_terms"]) == (
        "Kaveri Industrial Components Ltd",
        "29AABCK4321P1Z9",
        "Net 45",
    )
    assert kaveri["supplier_primary_address"] in fake.docs["Address"]
    assert sorted(fake.docs["Purchase Order"]) == [f"45000121{n:02d}" for n in range(1, 11)]

    user = fake.docs["User"][INTEGRATION_USER]
    assert (user["api_key"], user["api_secret"]) == ("the-key", "the-secret")
    assert {r["role"] for r in user["roles"]} == {"Purchase User", "Accounts User", "Stock User"}


def test_goods_receipts_point_at_their_purchase_order_lines() -> None:
    fake = FakeErpNext()
    run(fake)
    receipts = {doc["items"][0]["purchase_order"]: doc for doc in fake.docs["Purchase Receipt"].values()}
    assert len(receipts) == 10
    freight = receipts["4500012105"]
    po_rows = {row["name"] for row in fake.docs["Purchase Order"]["4500012105"]["items"]}
    assert [line["qty"] for line in freight["items"]] == [4.0, 4.0]
    assert {line["purchase_order_item"] for line in freight["items"]} == po_rows
    assert freight["set_posting_time"] == 1


def test_running_setup_again_changes_nothing() -> None:
    fake = FakeErpNext()
    run(fake)
    created = len(fake.inserts)
    run(fake)
    assert len(fake.inserts) == created


def test_wrong_admin_password_is_reported() -> None:
    with pytest.raises(SetupError, match="401"):
        setup("http://erpnext.test", "wrong", "k", "s", today=TODAY, transport=FakeErpNext().transport(), log=print)


def test_unexpected_numbering_is_reported() -> None:
    fake = FakeErpNext()
    # Someone already numbers suppliers differently on this site.
    fake.docs["Document Naming Rule"]["rule"] = {
        "name": "rule",
        "document_type": "Supplier",
        "prefix": "SUP-",
        "prefix_digits": 4,
        "counter": 0,
    }
    with pytest.raises(SetupError, match="numbered SUP-0001, expected 100010"):
        run(fake)
