import { screen, waitFor, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { fakeApi, problem } from "@/test/fake-api";
import { invoiceItem, page, summary, USERS } from "@/test/fixtures";
import { currentUrl, renderRoute } from "@/test/render";

import { OverviewPage } from "./OverviewPage";

function renderOverview(user = USERS.approver) {
  fakeApi.fallback("GET", "/api/v1/analytics/summary", summary());
  fakeApi.fallback("GET", "/api/v1/invoices", page([]));
  return renderRoute(<OverviewPage />, { user });
}

function summaryDays() {
  return fakeApi.calls("/api/v1/analytics/summary").map((c) => c.query.get("days"));
}

describe("OverviewPage", () => {
  it("shows the headline numbers for the period", async () => {
    renderOverview();
    expect(await screen.findByText("₹1.85 Cr")).toBeInTheDocument();
    expect(screen.getByText("132 invoices processed")).toBeInTheDocument();
    expect(screen.getByText("72%")).toBeInTheDocument();
    expect(screen.getByText("5.5 h")).toBeInTheDocument();
    expect(screen.getByText("₹8.12 L · oldest 30 h")).toBeInTheDocument();
    expect(screen.getByText("₹1,84,50,000")).toBeInTheDocument(); // 12-month total of the monthly series
  });

  it("ranks top vendors and exceptions by rule", async () => {
    renderOverview();
    const vendors = await screen.findByRole("list", { name: "Top vendors by approved spend" });
    expect(within(vendors).getByText("Kaveri Industrial Components Ltd")).toBeInTheDocument();
    expect(within(vendors).getByText("₹42 L")).toBeInTheDocument();
    const exceptions = screen.getByRole("list", { name: "Exceptions by validation rule" });
    expect(within(exceptions).getByText("Price match (2-way)")).toBeInTheDocument();
  });

  it("changes the reporting period", async () => {
    const { user } = renderOverview();
    await screen.findByText("₹1.85 Cr");
    await user.click(screen.getByRole("button", { name: "30 days" }));
    await waitFor(() => expect(summaryDays()).toEqual(["90", "30"]));
    expect(screen.getByText("Approved spend, last 30 days")).toBeInTheDocument();
  });

  it("says when the review queue is clear and nothing is ranked", async () => {
    fakeApi.on(
      "GET",
      "/api/v1/analytics/summary",
      summary({
        kpis: { ...summary().kpis, review_queue_count: 0, oldest_review_hours: null },
        top_vendors: [],
        exceptions: [],
      }),
    );
    renderOverview();
    expect(await screen.findByText("Queue is clear")).toBeInTheDocument();
    expect(screen.getByText("No approved invoices in this period.")).toBeInTheDocument();
    expect(screen.getByText("No exceptions in this period.")).toBeInTheDocument();
    expect(screen.getByText("Nothing waiting")).toBeInTheDocument();
    expect(screen.getByText("No invoices yet")).toBeInTheDocument();
  });

  it("lists invoices needing attention and recent activity", async () => {
    fakeApi.on("GET", "/api/v1/invoices", (request) =>
      request.query.getAll("status").length
        ? page([invoiceItem(), invoiceItem({ id: "inv-f", status: "failed", vendor: null, vendor_name: "Unknown Traders", review_reasons: null })])
        : page([invoiceItem({ id: "inv-r", invoice_number: "RECENT-1", status: "posted" })]),
    );
    const { user, router } = renderOverview();

    const reason = await screen.findByText(/billed at ₹1,595.00/);
    expect(reason.closest("a")).toHaveAttribute("href", "/invoices/inv-1");
    const failed = screen.getByText("Unknown Traders").closest("a")!;
    expect(within(failed).getByText("Failed")).toBeInTheDocument();
    expect(screen.getByText("RECENT-1")).toBeInTheDocument();

    await user.click(screen.getByText("RECENT-1"));
    expect(currentUrl(router)).toBe("/invoices/inv-r");
  });

  it("offers upload to clerks but not viewers", async () => {
    const { unmount } = renderOverview(USERS.clerk);
    expect(await screen.findByRole("button", { name: "Upload invoices" })).toBeInTheDocument();
    unmount();
    renderOverview(USERS.viewer);
    await screen.findByText("₹1.85 Cr");
    expect(screen.queryByRole("button", { name: "Upload invoices" })).not.toBeInTheDocument();
  });

  it("shows an error when the summary can't be loaded", async () => {
    fakeApi.on("GET", "/api/v1/analytics/summary", problem(500, "Analytics views are missing"));
    renderOverview();
    expect(await screen.findByText("Analytics views are missing")).toBeInTheDocument();
  });
});
