import { screen, waitFor, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { fakeApi, problem } from "@/test/fake-api";
import { invoiceItem, page, USERS, vendor } from "@/test/fixtures";
import { currentUrl, renderRoute } from "@/test/render";

import { InvoicesPage } from "./InvoicesPage";

function lastQuery() {
  const calls = fakeApi.calls("/api/v1/invoices", "GET");
  return calls[calls.length - 1]?.query;
}

function renderInvoices(url = "/invoices", user = USERS.approver) {
  fakeApi.fallback("GET", "/api/v1/vendors", [vendor(), vendor({ id: "v-blue", name: "Bluepeak Logistics", erp_id: "100020" })]);
  return renderRoute(<InvoicesPage />, { path: "/invoices", url, user });
}

describe("InvoicesPage", () => {
  it("lists invoices with vendor, amount and status", async () => {
    fakeApi.on(
      "GET",
      "/api/v1/invoices",
      page([
        invoiceItem(),
        invoiceItem({ id: "inv-2", status: "received", invoice_number: null, vendor: null, vendor_name: null, total_amount: null }),
        invoiceItem({ id: "inv-3", status: "posted", invoice_number: "UT-77", vendor: null, vendor_name: "Unknown Traders" }),
      ]),
    );
    renderInvoices();

    const row = (await screen.findByText("KIC/26-27/0412")).closest("tr")!;
    expect(within(row).getByText("Kaveri Industrial Components Ltd")).toBeInTheDocument();
    expect(within(row).getByText("ERP 100010")).toBeInTheDocument();
    expect(within(row).getByText("₹96,170.00")).toBeInTheDocument();
    expect(within(row).getByText("Needs review")).toBeInTheDocument();
    expect(screen.getByText("Reading…")).toBeInTheDocument();
    expect(screen.getByText("Not in vendor master")).toBeInTheDocument();
    expect(screen.getByText("1–3 of 3")).toBeInTheDocument();
    expect(lastQuery()?.get("sort")).toBe("-created_at");
  });

  it("opens an invoice when its row is clicked", async () => {
    fakeApi.on("GET", "/api/v1/invoices", page([invoiceItem()]));
    const { user, router } = renderInvoices();
    await user.click(await screen.findByText("kaveri-0412.pdf"));
    expect(currentUrl(router)).toBe("/invoices/inv-1");
  });

  it("filters by status tab and vendor through the URL", async () => {
    fakeApi.on("GET", "/api/v1/invoices", page([invoiceItem()]));
    const { user, router } = renderInvoices();
    await screen.findByText("KIC/26-27/0412");

    await user.click(screen.getByRole("button", { name: "In progress" }));
    expect(screen.getByRole("button", { name: "In progress" })).toHaveAttribute("aria-pressed", "true");
    await waitFor(() => expect(lastQuery()?.getAll("status")).toEqual(["received", "processing", "approved"]));
    expect(currentUrl(router)).toBe("/invoices?tab=in-flight");

    await user.selectOptions(screen.getByRole("combobox", { name: "Vendor" }), "Bluepeak Logistics");
    await waitFor(() => expect(lastQuery()?.get("vendor_id")).toBe("v-blue"));

    await user.click(screen.getByRole("button", { name: "All" }));
    await waitFor(() => expect(currentUrl(router)).toBe("/invoices?vendor=v-blue"));
  });

  it("debounces the search box into a query", async () => {
    fakeApi.on("GET", "/api/v1/invoices", page([]));
    const { user, router } = renderInvoices();
    await user.type(screen.getByRole("textbox", { name: "Search invoices" }), "kaveri");
    await waitFor(() => expect(lastQuery()?.get("q")).toBe("kaveri"));
    expect(currentUrl(router)).toBe("/invoices?q=kaveri");
    expect(fakeApi.calls("/api/v1/invoices").filter((c) => c.query.get("q") === "kav")).toHaveLength(0);
    expect(await screen.findByText("No invoices match")).toBeInTheDocument();
  });

  it("pages through results", async () => {
    fakeApi.on("GET", "/api/v1/invoices", (request) => {
      const current = Number(request.query.get("page"));
      return page([invoiceItem({ id: `inv-p${current}`, invoice_number: `INV-${current}` })], { page: current, page_size: 20, total: 45 });
    });
    const { user } = renderInvoices();
    expect(await screen.findByText("1–20 of 45")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Previous" })).toBeDisabled();

    await user.click(screen.getByRole("button", { name: "Next" }));
    expect(await screen.findByText("INV-2")).toBeInTheDocument();
    expect(screen.getByText("21–40 of 45")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Next" }));
    expect(await screen.findByText("41–45 of 45")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Next" })).toBeDisabled();
    await user.click(screen.getByRole("button", { name: "Previous" }));
    expect(await screen.findByText("21–40 of 45")).toBeInTheDocument();
  });

  it("only offers upload to roles that can upload", async () => {
    fakeApi.on("GET", "/api/v1/invoices", page([]));
    renderInvoices("/invoices", USERS.viewer);
    await screen.findByText("No invoices match");
    expect(screen.queryByRole("button", { name: "Upload invoices" })).not.toBeInTheDocument();
  });

  it("shows an error with a retry", async () => {
    let fail = true;
    fakeApi.on("GET", "/api/v1/invoices", () => (fail ? problem(500, "Database unavailable") : page([invoiceItem()])));
    const { user } = renderInvoices();
    expect(await screen.findByText("Database unavailable")).toBeInTheDocument();
    fail = false;
    await user.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByText("KIC/26-27/0412")).toBeInTheDocument();
  });

  it("opens the upload dialog", async () => {
    fakeApi.on("GET", "/api/v1/invoices", page([]));
    const { user } = renderInvoices();
    await user.click(screen.getByRole("button", { name: "Upload invoices" }));
    expect(screen.getByRole("dialog", { name: "Upload invoices" })).toBeInTheDocument();
  });
});
