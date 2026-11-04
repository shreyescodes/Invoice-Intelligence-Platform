import { screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { fakeApi, problem } from "@/test/fake-api";
import { USERS, vendor } from "@/test/fixtures";
import { currentUrl, renderRoute } from "@/test/render";

import { VendorsPage } from "./VendorsPage";

const renderVendors = () => renderRoute(<VendorsPage />, { path: "/vendors", user: USERS.viewer });

describe("VendorsPage", () => {
  it("lists the vendor master with spend and terms", async () => {
    fakeApi.on("GET", "/api/v1/vendors", [
      vendor(),
      vendor({ id: "v-old", name: "Old Supplies Co", is_active: false, tax_id: null, city: null, open_count: 0, last_invoice_date: null }),
    ]);
    renderVendors();

    const kaveri = (await screen.findByText("Kaveri Industrial Components Ltd")).closest("tr")!;
    expect(within(kaveri).getByText("29AABCK4321P1Z9")).toBeInTheDocument();
    expect(within(kaveri).getByText("Net 45")).toBeInTheDocument();
    expect(within(kaveri).getByText("₹13,40,500")).toBeInTheDocument();

    const old = screen.getByText("Old Supplies Co").closest("tr")!;
    expect(within(old).getByText("Inactive")).toBeInTheDocument();
    expect(within(old).getAllByText("—")).toHaveLength(4);
    expect(screen.getByText(/last synced/)).toBeInTheDocument();
  });

  it("opens the vendor's invoices", async () => {
    fakeApi.on("GET", "/api/v1/vendors", [vendor()]);
    const { user, router } = renderVendors();
    await user.click(await screen.findByText("Kaveri Industrial Components Ltd"));
    expect(currentUrl(router)).toBe("/invoices?vendor=v-kaveri");
  });

  it("explains an empty vendor master", async () => {
    fakeApi.on("GET", "/api/v1/vendors", []);
    renderVendors();
    expect(await screen.findByText("No vendors yet")).toBeInTheDocument();
    expect(screen.queryByText(/last synced/)).not.toBeInTheDocument();
  });

  it("shows a load error", async () => {
    fakeApi.on("GET", "/api/v1/vendors", problem(500, "ERP replica unavailable"));
    renderVendors();
    expect(await screen.findByText("ERP replica unavailable")).toBeInTheDocument();
  });
});
