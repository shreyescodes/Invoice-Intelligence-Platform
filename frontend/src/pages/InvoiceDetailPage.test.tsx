import { screen, waitFor, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import type { InvoiceDetail } from "@/lib/api";
import { fakeApi, problem } from "@/test/fake-api";
import { invoiceDetail, USERS } from "@/test/fixtures";
import { renderRoute } from "@/test/render";

import { InvoiceDetailPage } from "./InvoiceDetailPage";

function renderDetail(invoice: InvoiceDetail | Response = invoiceDetail(), user = USERS.approver) {
  fakeApi.on("GET", "/api/v1/invoices/:id", invoice);
  fakeApi.fallback("GET", "/api/v1/invoices/:id/preview", new Response("png", { headers: { "X-Page-Count": "1" } }));
  return renderRoute(<InvoiceDetailPage />, { path: "/invoices/:id", url: "/invoices/inv-1", user });
}

const heading = () => screen.findByRole("heading", { level: 1 });

describe("InvoiceDetailPage", () => {
  it("explains why an invoice needs review", async () => {
    renderDetail();
    expect(await heading()).toHaveTextContent("KIC/26-27/0412");
    const why = screen.getByText("Why this invoice needs review").parentElement!;
    expect(within(why).getByText(/billed at ₹1,595.00 vs PO price/)).toBeInTheDocument();
    expect(screen.getByText((_, el) => el?.tagName === "P" && /received .+ by Ravi Clerk$/.test(el.textContent ?? ""))).toBeInTheDocument();
    expect(screen.getByText("PDF text layer · 94% confidence")).toBeInTheDocument();
  });

  it("lists failed checks first, with readable names", async () => {
    renderDetail(
      invoiceDetail({
        checks: [
          { code: "VENDOR_MATCH", status: "pass", message: "Matched by tax ID", details: null },
          { code: "KAVERI_SPEND_WATCH", status: "warn", message: "Sampled this quarter", details: null },
          { code: "DUPLICATE", status: "fail", message: "Already received", details: null },
        ],
      }),
    );
    expect(await screen.findByText("1 of 3 checks passed")).toBeInTheDocument();
    const list = screen.getByText("Already received").closest("ul")!;
    const items = within(list).getAllByRole("listitem").map((li) => li.textContent);
    expect(items).toEqual([
      expect.stringContaining("Already received"),
      expect.stringContaining("Kaveri spend watch"),
      expect.stringContaining("Matched by tax ID"),
    ]);
  });

  it("flags line items with price and goods-receipt problems", async () => {
    renderDetail();
    const hose = (await screen.findByText("Hydraulic hose assembly 3/4 in")).closest("tr")!;
    expect(within(hose).getByText("PO ₹1,450.00 (+10.0%)")).toBeInTheDocument();
    expect(hose).toHaveClass("bg-critical-soft");
    const sensor = screen.getByText("Inductive proximity sensor M18").closest("tr")!;
    expect(within(sensor).getByText("6 received")).toBeInTheDocument();
    expect(screen.getByLabelText("Low confidence 62%")).toBeInTheDocument();
  });

  it("shows the risk score, its drivers and the audit trail", async () => {
    renderDetail(invoiceDetail({ anomaly_score: 0.83 }));
    await heading();
    expect(screen.getByText("High risk")).toBeInTheDocument();
    expect(screen.getByText("Unit price is 10% above this vendor's usual")).toBeInTheDocument();
    expect(screen.getByText("Isolation forest · iforest-2026-10")).toBeInTheDocument();
    const activity = screen.getByText("Audit trail").closest("div")!.parentElement!.parentElement!;
    expect(within(activity).getByText("Uploaded")).toBeInTheDocument();
    expect(within(activity).getByText("Routed to review")).toBeInTheDocument();
  });

  it("approves with a comment, acknowledging the exceptions being overridden", async () => {
    const approved = invoiceDetail({ status: "approved", allowed_actions: [] });
    fakeApi.on("POST", "/api/v1/invoices/:id/approve", () => {
      fakeApi.on("GET", "/api/v1/invoices/:id", approved); // the server's state after the decision
      return approved;
    });
    const { user } = renderDetail();
    await user.click(await screen.findByRole("button", { name: "Approve" }));

    const dialog = screen.getByRole("dialog", { name: "Approve invoice" });
    expect(within(dialog).getByText("You are overriding these exceptions")).toBeInTheDocument();
    await user.type(within(dialog).getByLabelText(/Comment/), "Rate increase agreed");
    await user.click(within(dialog).getByRole("button", { name: "Approve and post" }));

    expect(await screen.findByText("Invoice approved and queued for ERP posting")).toBeInTheDocument();
    expect(fakeApi.calls("/api/v1/invoices/inv-1/approve")[0]?.body).toEqual({ comment: "Rate increase agreed" });
    await waitFor(() => expect(screen.queryByRole("button", { name: "Approve" })).not.toBeInTheDocument());
    expect(screen.getByText("Approved", { selector: "span" })).toBeInTheDocument();
  });

  it("sends no comment when the approver leaves it blank", async () => {
    fakeApi.on("POST", "/api/v1/invoices/:id/approve", invoiceDetail({ status: "approved", allowed_actions: [] }));
    const { user } = renderDetail();
    await user.click(await screen.findByRole("button", { name: "Approve" }));
    await user.click(screen.getByRole("button", { name: "Approve and post" }));
    await waitFor(() => expect(fakeApi.calls("/api/v1/invoices/inv-1/approve")[0]?.body).toEqual({ comment: null }));
  });

  it("keeps the dialog open and shows the reason when approval is refused", async () => {
    fakeApi.on(
      "POST",
      "/api/v1/invoices/:id/approve",
      problem(403, "Invoices above 1,000,000 need an administrator's approval", "forbidden"),
    );
    const { user } = renderDetail();
    await user.click(await screen.findByRole("button", { name: "Approve" }));
    await user.click(screen.getByRole("button", { name: "Approve and post" }));
    expect(await screen.findByText("Invoices above 1,000,000 need an administrator's approval")).toBeInTheDocument();
    expect(screen.getByRole("dialog", { name: "Approve invoice" })).toBeInTheDocument();
  });

  it("requires a reason to reject", async () => {
    fakeApi.on("POST", "/api/v1/invoices/:id/reject", invoiceDetail({ status: "rejected", allowed_actions: [] }));
    const { user } = renderDetail();
    await user.click(await screen.findByRole("button", { name: "Reject" }));
    const dialog = screen.getByRole("dialog", { name: "Reject invoice" });
    const submit = within(dialog).getByRole("button", { name: "Reject invoice" });
    expect(submit).toBeDisabled();
    await user.type(within(dialog).getByLabelText(/Reason for rejection/), "  Price not agreed  ");
    expect(submit).toBeEnabled();
    await user.click(submit);
    expect(await screen.findByText("Invoice rejected")).toBeInTheDocument();
    expect(fakeApi.calls("/api/v1/invoices/inv-1/reject")[0]?.body).toEqual({ comment: "Price not agreed" });
  });

  it("cancels a decision without saving", async () => {
    const { user } = renderDetail();
    await user.click(await screen.findByRole("button", { name: "Reject" }));
    await user.click(screen.getByRole("button", { name: "Cancel" }));
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(fakeApi.calls("/api/v1/invoices/inv-1/reject")).toHaveLength(0);
  });

  it("tells the uploader why they can't decide", async () => {
    renderDetail(invoiceDetail({ allowed_actions: [] }), USERS.clerk);
    expect(await screen.findByText(/an approver other than the uploader has to review it/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Approve" })).not.toBeInTheDocument();
  });

  it("lets an administrator retry a failed posting", async () => {
    fakeApi.on("POST", "/api/v1/invoices/:id/retry", invoiceDetail({ status: "approved", allowed_actions: [] }));
    const { user } = renderDetail(
      invoiceDetail({
        status: "failed",
        failure_stage: "posting",
        last_error: "ERP rejected the document: period closed",
        allowed_actions: ["retry"],
      }),
      USERS.admin,
    );
    expect(await screen.findByText("Posting failed")).toBeInTheDocument();
    expect(screen.getByText("ERP rejected the document: period closed")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Retry posting" }));
    expect(await screen.findByText("Retry queued")).toBeInTheDocument();
    expect(fakeApi.calls("/api/v1/invoices/inv-1/retry", "POST")).toHaveLength(1);
  });

  it("reports a failed retry", async () => {
    fakeApi.on("POST", "/api/v1/invoices/:id/retry", problem(409, "Only failed invoices can be retried", "invalid_state"));
    const { user } = renderDetail(invoiceDetail({ status: "failed", failure_stage: null, allowed_actions: ["retry"] }), USERS.admin);
    expect(await screen.findByText("Processing failed")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Retry processing" }));
    expect(await screen.findByText("Only failed invoices can be retried")).toBeInTheDocument();
  });

  it("confirms an automatic posting", async () => {
    renderDetail(invoiceDetail({ status: "posted", auto_approved: true, erp_document_number: "5105600123", allowed_actions: [] }));
    expect(await screen.findByText("Posted to the ERP as document 5105600123")).toBeInTheDocument();
    expect(screen.getByText(/Approved automatically/)).toBeInTheDocument();
  });

  it("names the approver of a manual posting and of a rejection", async () => {
    const approver = { id: USERS.approver.id, full_name: USERS.approver.full_name, role: "approver" as const };
    const { unmount } = renderDetail(
      invoiceDetail({ status: "posted", decided_by: approver, decided_at: "2026-11-01T10:00:00Z", erp_document_number: "51", allowed_actions: [] }),
    );
    expect(await screen.findByText(/Approved by Priya Approver/)).toBeInTheDocument();
    unmount();

    renderDetail(invoiceDetail({ status: "rejected", decided_by: approver, decision_comment: "Duplicate of KIC/0399", allowed_actions: [] }));
    expect(await screen.findByText("Rejected by Priya Approver")).toBeInTheDocument();
    expect(screen.getByText("Duplicate of KIC/0399")).toBeInTheDocument();
  });

  it("shows progress while the document is being read", async () => {
    renderDetail(
      invoiceDetail({ status: "processing", extraction_method: null, invoice_number: null, checks: [], line_items: [], allowed_actions: [] }),
    );
    expect(await heading()).toHaveTextContent("kaveri-0412.pdf");
    expect(screen.getByText("Extracting and validating")).toBeInTheDocument();
    expect(screen.getByText("Reading the document…")).toBeInTheDocument();
  });

  it("handles an invoice that doesn't exist", async () => {
    renderDetail(problem(404, "Invoice not found", "not_found"));
    expect(await screen.findByText("It may have been removed, or the link is wrong.")).toBeInTheDocument();
  });

  it("offers a retry when loading fails", async () => {
    renderDetail(problem(500, "Database unavailable"));
    expect(await screen.findByText("Database unavailable")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Try again" })).toBeInTheDocument();
  });
});
