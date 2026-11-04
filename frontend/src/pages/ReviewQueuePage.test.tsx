import { screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { fakeApi, problem } from "@/test/fake-api";
import { invoiceItem, page, USERS } from "@/test/fixtures";
import { currentUrl, renderRoute } from "@/test/render";

import { ReviewQueuePage } from "./ReviewQueuePage";

const renderQueue = () => renderRoute(<ReviewQueuePage />, { path: "/review", user: USERS.approver });

describe("ReviewQueuePage", () => {
  it("lists waiting invoices oldest first with their top reasons", async () => {
    fakeApi.on(
      "GET",
      "/api/v1/invoices",
      page([
        invoiceItem({ review_reasons: ["Reason one", "Reason two", "Reason three", "Reason four", "Reason five"] }),
        invoiceItem({ id: "inv-2", vendor: null, vendor_name: null, file_name: "scan-17.pdf", invoice_number: null, po_number: null }),
      ]),
    );
    const { user, router } = renderQueue();

    expect(await screen.findByText("2 invoices could not be approved automatically. Oldest first.")).toBeInTheDocument();
    expect(screen.getByText("Reason three")).toBeInTheDocument();
    expect(screen.queryByText("Reason four")).not.toBeInTheDocument();
    expect(screen.getByText("+2 more")).toBeInTheDocument();
    expect(screen.getByText("scan-17.pdf")).toBeInTheDocument();
    expect(screen.getByText(/No invoice number · No PO/)).toBeInTheDocument();

    const query = fakeApi.calls("/api/v1/invoices")[0]?.query;
    expect(query?.getAll("status")).toEqual(["needs_review"]);
    expect(query?.get("sort")).toBe("created_at");

    await user.click(screen.getByText("scan-17.pdf"));
    expect(currentUrl(router)).toBe("/invoices/inv-2");
  });

  it("celebrates an empty queue", async () => {
    fakeApi.on("GET", "/api/v1/invoices", page([], { total: 0 }));
    renderQueue();
    expect(await screen.findByText("All caught up")).toBeInTheDocument();
    expect(screen.getByText("0 invoices could not be approved automatically. Oldest first.")).toBeInTheDocument();
  });

  it("uses the singular for one invoice", async () => {
    fakeApi.on("GET", "/api/v1/invoices", page([invoiceItem()]));
    renderQueue();
    expect(await screen.findByText("1 invoice could not be approved automatically. Oldest first.")).toBeInTheDocument();
  });

  it("shows a load error", async () => {
    fakeApi.on("GET", "/api/v1/invoices", problem(503, "Service unavailable"));
    renderQueue();
    expect(await screen.findByText("Service unavailable")).toBeInTheDocument();
  });
});
