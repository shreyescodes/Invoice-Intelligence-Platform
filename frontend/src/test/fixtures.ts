/** Realistic API payloads, typed against the generated OpenAPI schema so they can't drift from the contract. */
import type { AskResult, InvoiceDetail, InvoiceListItem, InvoicePage, Meta, Role, Summary, User, Vendor } from "@/lib/api";

const NOW = new Date().toISOString();
const hoursAgo = (h: number) => new Date(Date.now() - h * 3_600_000).toISOString();

export const USERS: Record<Role | "approver2", User> = {
  admin: { id: "u-admin", email: "admin@example.test", full_name: "Asha Admin", role: "admin" },
  approver: { id: "u-approver", email: "approver@example.test", full_name: "Priya Approver", role: "approver" },
  approver2: { id: "u-approver-2", email: "second@example.test", full_name: "Second Approver", role: "approver" },
  clerk: { id: "u-clerk", email: "clerk@example.test", full_name: "Ravi Clerk", role: "clerk" },
  viewer: { id: "u-viewer", email: "viewer@example.test", full_name: "Vik Viewer", role: "viewer" },
};

export function meta(overrides: Partial<Meta> = {}): Meta {
  return {
    version: "1.0.0",
    environment: "test",
    demo_mode: false,
    demo_accounts: [],
    llm_enabled: false,
    llm_model: null,
    extractor: "pdf_text",
    currency: "INR",
    auto_approve_limit: "250000.00",
    approver_limit: "1000000.00",
    anomaly_review_threshold: 0.5,
    ...overrides,
  };
}

export const KAVERI = { id: "v-kaveri", erp_id: "100010", name: "Kaveri Industrial Components Ltd", tax_id: "29AABCK4321P1Z9" };

export function invoiceItem(overrides: Partial<InvoiceListItem> = {}): InvoiceListItem {
  return {
    id: "inv-1",
    status: "needs_review",
    file_name: "kaveri-0412.pdf",
    vendor: KAVERI,
    vendor_name: KAVERI.name,
    invoice_number: "KIC/26-27/0412",
    po_number: "4500012101",
    invoice_date: "2026-10-28",
    due_date: "2026-12-12",
    currency: "INR",
    total_amount: "96170.00",
    anomaly_score: 0.21,
    extraction_confidence: 0.94,
    auto_approved: false,
    review_reasons: ["Line 1 is billed at ₹1,595.00 vs PO price ₹1,450.00 (+10.0%)"],
    created_at: hoursAgo(3),
    updated_at: hoursAgo(3),
    ...overrides,
  };
}

export function page(items: InvoiceListItem[], overrides: Partial<InvoicePage> = {}): InvoicePage {
  return { items, total: items.length, page: 1, page_size: 20, ...overrides };
}

export function invoiceDetail(overrides: Partial<InvoiceDetail> = {}): InvoiceDetail {
  return {
    ...invoiceItem(),
    content_type: "application/pdf",
    file_size: 48_213,
    vendor_tax_id: KAVERI.tax_id,
    subtotal: "81500.00",
    tax_amount: "14670.00",
    extraction_method: "pdf_text",
    field_confidence: { vendor_name: 1, invoice_number: 0.97, invoice_date: 0.62, po_number: 0.95 },
    anomaly_reasons: ["Unit price is 10% above this vendor's usual"],
    model_version: "iforest-2026-10",
    uploaded_by: { id: USERS.clerk.id, full_name: USERS.clerk.full_name, role: "clerk" },
    decided_by: null,
    decided_at: null,
    decision_comment: null,
    erp_document_number: null,
    posted_at: null,
    processed_at: hoursAgo(3),
    failure_stage: null,
    last_error: null,
    line_items: [
      { line_no: 1, description: "Hydraulic hose assembly 3/4 in", quantity: "40", unit_price: "1595.00", amount: "63800.00", po_item: "10" },
      { line_no: 2, description: "Inductive proximity sensor M18", quantity: "10", unit_price: "2350.00", amount: "23500.00", po_item: "20" },
    ],
    checks: [
      { code: "VENDOR_MATCH", status: "pass", message: "Matched to vendor 100010 by tax ID", details: null },
      {
        code: "PRICE_MATCH",
        status: "fail",
        message: "Line 1 is billed at ₹1,595.00 vs PO price ₹1,450.00 (+10.0%)",
        details: { lines: [{ line: "1", po_item: "10", invoice_price: "1595.00", po_price: "1450.00", variance_pct: "10.0" }] },
      },
      {
        code: "GOODS_RECEIPT",
        status: "fail",
        message: "Billed 10 EA but only 6 received",
        details: { items: [{ po_item: "20", billed: "10", open: "6.000" }] },
      },
      { code: "TAX_RATE", status: "warn", message: "Effective tax rate 18.01% does not match any GST slab", details: null },
    ],
    events: [
      { id: 1, action: "uploaded", from_status: null, to_status: "received", comment: null, details: null, actor: { id: USERS.clerk.id, full_name: USERS.clerk.full_name, role: "clerk" }, created_at: hoursAgo(3) },
      { id: 2, action: "processing_started", from_status: "received", to_status: "processing", comment: null, details: null, actor: null, created_at: hoursAgo(3) },
      { id: 3, action: "routed_to_review", from_status: "processing", to_status: "needs_review", comment: null, details: null, actor: null, created_at: hoursAgo(3) },
    ],
    allowed_actions: ["approve", "reject"],
    ...overrides,
  };
}

export function vendor(overrides: Partial<Vendor> = {}): Vendor {
  return {
    id: KAVERI.id,
    erp_id: KAVERI.erp_id,
    name: KAVERI.name,
    tax_id: KAVERI.tax_id,
    city: "Bengaluru",
    currency: "INR",
    payment_terms_days: 45,
    is_active: true,
    synced_at: hoursAgo(1),
    invoice_count: 14,
    open_count: 2,
    total_spend: "1340500.00",
    last_invoice_date: "2026-10-28",
    ...overrides,
  };
}

export function summary(overrides: Partial<Summary> = {}): Summary {
  return {
    period_days: 90,
    kpis: {
      invoices_received: 140,
      invoices_processed: 132,
      spend_approved: 18_500_000,
      straight_through_rate: 0.72,
      avg_cycle_hours: 5.5,
      review_queue_count: 6,
      review_queue_value: 812_000,
      oldest_review_hours: 30,
      failed_count: 1,
    },
    status_counts: { posted: 120, needs_review: 6 },
    monthly_spend: [
      { period: "2026-08", spend: 6_100_000, invoices: 40 },
      { period: "2026-09", spend: 6_250_000, invoices: 44 },
      { period: "2026-10", spend: 6_100_000, invoices: 48 },
    ],
    top_vendors: [{ name: KAVERI.name, value: 4_200_000, count: 31 }],
    exceptions: [{ name: "PRICE_MATCH", value: 9, count: 9 }],
    ...overrides,
  };
}

export function askResult(overrides: Partial<AskResult> = {}): AskResult {
  return {
    question: "Spend by vendor this quarter",
    answer: "Kaveri Industrial Components Ltd had the highest approved spend.",
    sql: "SELECT vendor_name, SUM(total_amount) AS total_spend FROM analytics_invoices GROUP BY 1",
    columns: ["vendor_name", "invoices", "total_spend"],
    rows: [
      [KAVERI.name, 31, 4_200_000],
      ["Bluepeak Logistics", 12, null],
    ],
    source: "catalog",
    chart: "bar",
    model: null,
    truncated: false,
    ...overrides,
  };
}

export { NOW };
