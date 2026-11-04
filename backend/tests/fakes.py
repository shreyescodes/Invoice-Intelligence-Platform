"""Test doubles.

`FakeErpNext` serves the parts of Frappe's REST API that ErpNextClient uses, over an httpx
MockTransport, holding the demo company from app/demo/demo_company.json the way `iip erpnext-setup`
books it into a real site. The same client runs against a live ERPNext in tests/integration.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from decimal import Decimal
from typing import Any
from urllib.parse import unquote

import httpx

from app.demo.erpnext_setup import DATA_FILE, item_code

API_KEY, API_SECRET = "test-key", "test-secret"
POSTING_DATE = "2026-10-30"


def row_name(po: str, line: str) -> str:
    """ERPNext names child rows with a 10-character hash."""
    return hashlib.sha1(f"{po}/{line}".encode()).hexdigest()[:10]  # noqa: S324 - an identifier, not security


class FakeErpNext:
    def __init__(self) -> None:
        data = json.loads(DATA_FILE.read_text(encoding="utf-8"))
        company = data["company"]
        self.company = {
            "name": company["name"],
            "company_name": company["name"],
            "default_currency": "INR",
            "tax_id": company["tax_id"],
        }
        address = company["address"]
        self.company_addresses = [
            {
                "address_line1": address["line1"],
                "address_line2": address["line2"],
                "city": address["city"],
                "pincode": address["postal_code"],
                "state": address["region"],
                "country": address["country"],
                "is_your_company_address": 1,
                "link_doctype": "Company",  # from the address's Dynamic Link child table
                "link_name": company["name"],
            }
        ]
        self.suppliers: dict[str, dict[str, Any]] = {}
        self.addresses: dict[str, dict[str, Any]] = {}
        for s in data["suppliers"]:
            address = f"{s['name']}-Billing"
            self.suppliers[s["number"]] = {
                "name": s["number"],
                "supplier_name": s["name"],
                "tax_id": s["tax_id"],
                "default_currency": s["currency"],
                "payment_terms": f"Net {s['payment_terms_days']}",
                "supplier_primary_address": address,
                "disabled": 0,
            }
            self.addresses[address] = {
                "address_line1": s["street"],
                "city": s["city"],
                "pincode": s["postal_code"],
                "state": s["region"],
            }
        self.purchase_orders: dict[str, dict[str, Any]] = {
            po["number"]: {
                "name": po["number"],
                "docstatus": 1,
                "supplier": po["supplier"],
                "company": company["name"],
                "currency": po["currency"],
                "conversion_rate": 1,
                "transaction_date": po["order_date"],
                "items": [
                    {
                        "name": row_name(po["number"], line["line"]),
                        "item_code": item_code(line["description"]),
                        "item_name": line["description"],
                        "qty": float(line["quantity"]),
                        "uom": line["unit"],
                        "rate": float(line["price"]),
                        "received_qty": float(line["received"]),
                        "conversion_factor": 1.0,
                    }
                    for line in po["lines"]
                ],
            }
            for po in data["purchase_orders"]
        }
        self.invoices: list[dict[str, Any]] = []
        self.requests: list[httpx.Request] = []
        self.unavailable = 0  # respond 503 to this many upcoming requests
        self.down = False
        self.transport = httpx.MockTransport(self._handle)

    # --- What tests arrange and inspect --------------------------------------------------------------

    def po_line(self, po: str, index: int) -> dict[str, Any]:
        """A purchase order row, to change its ordered or received quantity."""
        line: dict[str, Any] = self.purchase_orders[po]["items"][index]
        return line

    def invoiced(self, po: str, index: int) -> Decimal:
        row = self.purchase_orders[po]["items"][index]["name"]
        return sum(
            (Decimal(str(i["qty"])) for inv in self.submitted() for i in inv["items"] if i["po_detail"] == row),
            Decimal(0),
        )

    def submitted(self) -> list[dict[str, Any]]:
        return [inv for inv in self.invoices if inv["docstatus"] == 1]

    def bill_elsewhere(self, po: str, index: int, qty: float) -> None:
        """Someone else invoices goods on this purchase order directly in ERPNext."""
        row = self.purchase_orders[po]["items"][index]
        self.invoices.append(
            {
                "name": f"ACC-PINV-MANUAL-{len(self.invoices) + 1}",
                "docstatus": 1,
                "remarks": "Entered by hand",
                "items": [{"po_detail": row["name"], "qty": qty, "purchase_order": po}],
            }
        )

    def cancel_invoices(self) -> None:
        for invoice in self.invoices:
            invoice["docstatus"] = 2

    # --- The REST API --------------------------------------------------------------------------------

    def _handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.down:
            raise httpx.ConnectError("connection refused", request=request)
        if self.unavailable > 0:
            self.unavailable -= 1
            return httpx.Response(503, text="Service Unavailable")
        if request.headers.get("authorization") != f"token {API_KEY}:{API_SECRET}":
            return httpx.Response(401, json={"exc_type": "AuthenticationError"})
        if request.url.path == "/api/method/ping":
            return httpx.Response(200, json={"message": "pong"})
        parts = [unquote(p) for p in request.url.path.split("/") if p]
        if parts[:2] != ["api", "resource"]:
            return httpx.Response(404, json={"exc_type": "PageDoesNotExistError"})
        doctype, name = parts[2], (parts[3] if len(parts) > 3 else None)
        if request.method == "POST" and doctype == "Purchase Invoice":
            return self._post_invoice(json.loads(request.content))
        filters = json.loads(request.url.params.get("filters", "[]"))
        if name is not None:
            doc = self._doc(doctype, name)
            return self._data(doc) if doc is not None else httpx.Response(404, json={"exc_type": "DoesNotExistError"})
        rows = self._rows(doctype, request)
        return self._data([row for row in rows if self._matches(row, filters)])

    def _doc(self, doctype: str, name: str) -> dict[str, Any] | None:
        lookups: dict[str, Callable[[str], dict[str, Any] | None]] = {
            "Company": lambda n: self.company if n == self.company["company_name"] else None,
            "Supplier": self.suppliers.get,
            "Address": self.addresses.get,
            "Payment Terms Template": lambda n: {"terms": [{"credit_days": int(n.removeprefix("Net "))}]},
            "Purchase Order": self.purchase_orders.get,
        }
        return lookups[doctype](name)

    def _rows(self, doctype: str, request: httpx.Request) -> list[dict[str, Any]]:
        if doctype == "Company":
            return [{"name": self.company["company_name"]}]
        if doctype == "Supplier":
            return list(self.suppliers.values())
        if doctype == "Purchase Order":
            return list(self.purchase_orders.values())
        if doctype == "Address":
            return list(self.company_addresses)
        if doctype == "Purchase Invoice Item":
            assert request.url.params["parent"] == "Purchase Invoice"
            return [
                {"po_detail": i["po_detail"], "qty": i["qty"], "purchase_order": i["purchase_order"], "docstatus": 1}
                for inv in self.submitted()
                for i in inv["items"]
            ]
        if doctype == "Purchase Invoice":
            return [{**inv, "posting_date": POSTING_DATE} for inv in self.invoices]
        if doctype == "Fiscal Year":
            return [{"name": "2026-2027"}]
        raise AssertionError(f"unexpected list of {doctype}")

    @staticmethod
    def _matches(row: dict[str, Any], filters: list[list[Any]]) -> bool:
        for *_child_table, field, op, value in filters:  # [field, op, value] or [child doctype, field, op, value]
            if field not in row:
                continue  # e.g. Fiscal Year date bounds: there is only one year
            if op == "=" and row[field] != value:
                return False
            if op == "like" and str(value).strip("%") not in str(row[field]):
                return False
        return True

    def _post_invoice(self, body: dict[str, Any]) -> httpx.Response:
        if body["supplier"] not in self.suppliers:
            message = f"Could not find <strong>Supplier</strong>: {body['supplier']}"
            return self._validation_error("LinkValidationError", message)
        rows = {row["name"]: (po, row) for po in self.purchase_orders.values() for row in po["items"]}
        for item in body["items"]:
            po, row = rows[item["po_detail"]]
            index = po["items"].index(row)
            if self.invoiced(po["name"], index) + Decimal(str(item["qty"])) > Decimal(str(row["qty"])):
                message = f"Cannot overbill for Item {row['item_code']} in row {index + 1} more than {row['qty']}"
                return self._validation_error("ValidationError", message)
        name = f"ACC-PINV-2026-{len(self.invoices) + 1:05d}"
        self.invoices.append({**body, "name": name})
        net = sum(Decimal(str(i["qty"])) * Decimal(str(i["rate"])) for i in body["items"])
        tax = sum(Decimal(str(t["tax_amount"])) for t in body["taxes"])
        return self._data({"name": name, "posting_date": POSTING_DATE, "grand_total": float(net + tax)})

    @staticmethod
    def _validation_error(kind: str, message: str) -> httpx.Response:
        messages = json.dumps([json.dumps({"message": message})])
        return httpx.Response(417, json={"exc_type": kind, "_server_messages": messages})

    @staticmethod
    def _data(data: object) -> httpx.Response:
        return httpx.Response(200, json={"data": data})


class FakeLLM:
    model = "fake-model"

    def __init__(self, replies: list[str] | Callable[[str, str], str]) -> None:
        self._replies = replies
        self.calls: list[tuple[str, str]] = []

    def complete(self, system: str, user: str, *, json_mode: bool = False) -> str:
        self.calls.append((system, user))
        if callable(self._replies):
            return self._replies(system, user)
        return self._replies.pop(0)
