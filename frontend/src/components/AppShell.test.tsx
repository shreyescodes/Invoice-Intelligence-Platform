import { screen, waitFor, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { fakeApi } from "@/test/fake-api";
import { invoiceItem, meta, page, USERS } from "@/test/fixtures";
import { currentUrl, renderRoute } from "@/test/render";

import { AppShell } from "./AppShell";

const children = [
  { index: true, element: <p>Overview body</p> },
  { path: "invoices", element: <p>Invoices body</p> },
];

function renderShell(user = USERS.approver) {
  fakeApi.fallback("GET", "/api/v1/invoices", page([]));
  return renderRoute(<AppShell />, { user, children });
}

describe("AppShell", () => {
  it("shows the signed-in user and their role", async () => {
    renderShell(USERS.clerk);
    const sidebar = screen.getAllByRole("navigation", { name: "Main" })[0]!.parentElement!;
    expect(within(sidebar).getByText("Ravi Clerk")).toBeInTheDocument();
    expect(within(sidebar).getByText("AP clerk")).toBeInTheDocument();
    expect(within(sidebar).getByText("RC")).toBeInTheDocument();
    expect(screen.getByText("Overview body")).toBeInTheDocument();
  });

  it("counts invoices waiting in the review queue", async () => {
    fakeApi.on("GET", "/api/v1/invoices", page([invoiceItem()], { total: 7 }));
    renderShell();
    const reviewLink = await screen.findByRole("link", { name: /Review queue/ });
    await waitFor(() => expect(reviewLink).toHaveTextContent("7"));
    const query = fakeApi.calls("/api/v1/invoices")[0]?.query;
    expect(query?.getAll("status")).toEqual(["needs_review"]);
    expect(query?.get("page_size")).toBe("1");
  });

  it("navigates between pages", async () => {
    const { user, router } = renderShell();
    await user.click(screen.getByRole("link", { name: "Invoices" }));
    expect(currentUrl(router)).toBe("/invoices");
    expect(screen.getByText("Invoices body")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Invoices" })).toHaveAttribute("aria-current", "page");
  });

  it("switches theme", async () => {
    const { user } = renderShell();
    await user.click(screen.getByRole("button", { name: "Switch to dark theme" }));
    expect(document.documentElement.dataset.theme).toBe("dark");
    expect(screen.getByRole("button", { name: "Switch to light theme" })).toBeInTheDocument();
  });

  it("signs out", async () => {
    const { user } = renderShell();
    await user.click(screen.getByRole("button", { name: "Sign out" }));
    expect(localStorage.getItem("iip-session")).toBeNull();
    await waitFor(() => expect(screen.queryByText("Priya Approver")).not.toBeInTheDocument());
  });

  it("labels the demo environment", async () => {
    fakeApi.on("GET", "/api/v1/meta", meta({ demo_mode: true, version: "2.0.0" }));
    renderShell();
    expect(await screen.findByText("Demo environment · v2.0.0")).toBeInTheDocument();
  });

  it("opens and closes the mobile menu", async () => {
    const { user } = renderShell();
    expect(screen.getAllByRole("navigation", { name: "Main" })).toHaveLength(1);
    await user.click(screen.getByRole("button", { name: "Open menu" }));
    expect(screen.getAllByRole("navigation", { name: "Main" })).toHaveLength(2);
    await user.click(screen.getByRole("button", { name: "Close menu" }));
    expect(screen.getAllByRole("navigation", { name: "Main" })).toHaveLength(1);
  });
});
