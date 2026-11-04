import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { fakeApi } from "@/test/fake-api";
import { meta, page, summary, USERS } from "@/test/fixtures";
import { signInAs } from "@/test/render";

/** App builds its browser router when the module loads, so start each test at a URL with fresh modules. */
async function renderAppAt(path: string) {
  window.history.replaceState(null, "", path);
  vi.resetModules();
  const { default: App } = await import("./App");
  fakeApi.fallback("GET", "/api/v1/meta", meta());
  fakeApi.fallback("GET", "/api/v1/invoices", page([]));
  fakeApi.fallback("GET", "/api/v1/analytics/summary", summary());
  return render(<App />);
}

describe("App", () => {
  it("sends anonymous visitors to sign in", async () => {
    await renderAppAt("/invoices");
    expect(await screen.findByRole("heading", { name: "Sign in" })).toBeInTheDocument();
    expect(window.location.pathname).toBe("/login");
  });

  it("returns to the requested page after signing in", async () => {
    fakeApi.on("POST", "/api/v1/auth/token", { access_token: "t", token_type: "bearer", expires_in: 3600, user: USERS.viewer });
    fakeApi.on("GET", "/api/v1/vendors", []);
    await renderAppAt("/vendors");
    const user = userEvent.setup();
    await user.type(await screen.findByLabelText("Email"), "viewer@example.test");
    await user.type(screen.getByLabelText("Password"), "correct-horse-battery");
    await user.click(screen.getByRole("button", { name: "Sign in" }));
    expect(await screen.findByRole("heading", { name: "Vendors" })).toBeInTheDocument();
    expect(window.location.pathname).toBe("/vendors");
  });

  it("loads the overview for a signed-in user", async () => {
    signInAs(USERS.approver);
    await renderAppAt("/");
    expect(await screen.findByRole("heading", { name: "Overview" })).toBeInTheDocument();
    expect(await screen.findByText("₹1.85 Cr")).toBeInTheDocument();
  });

  it("shows a not-found page for unknown paths", async () => {
    signInAs(USERS.approver);
    await renderAppAt("/no-such-page");
    expect(await screen.findByText("Page not found")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Back to overview" })).toHaveAttribute("href", "/");
  });
});
