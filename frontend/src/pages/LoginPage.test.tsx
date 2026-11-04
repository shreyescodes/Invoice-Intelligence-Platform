import { screen, waitFor } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { fakeApi, problem } from "@/test/fake-api";
import { meta, USERS } from "@/test/fixtures";
import { currentUrl, renderRoute } from "@/test/render";

import { LoginPage } from "./LoginPage";

function token(user = USERS.approver) {
  return { access_token: "t", token_type: "bearer", expires_in: 3600, user };
}

describe("LoginPage", () => {
  it("signs in and returns to the page the user came from", async () => {
    fakeApi.on("POST", "/api/v1/auth/token", token());
    const { user, router } = renderRoute(<LoginPage />, {
      path: "/login",
      url: { pathname: "/login", state: { from: "/invoices?tab=review" } },
    });

    await user.type(screen.getByLabelText("Email"), "approver@example.test");
    await user.type(screen.getByLabelText("Password"), "correct-horse-battery");
    await user.click(screen.getByRole("button", { name: "Sign in" }));

    await waitFor(() => expect(currentUrl(router)).toBe("/invoices?tab=review"));
    expect(fakeApi.calls("/api/v1/auth/token")[0]?.body).toMatchObject({ username: "approver@example.test" });
  });

  it("shows the API's reason when sign-in fails and stays on the page", async () => {
    fakeApi.on("POST", "/api/v1/auth/token", problem(401, "Incorrect email or password", "unauthenticated"));
    const { user, router } = renderRoute(<LoginPage />, { path: "/login" });

    await user.type(screen.getByLabelText("Email"), "approver@example.test");
    await user.type(screen.getByLabelText("Password"), "wrong");
    await user.click(screen.getByRole("button", { name: "Sign in" }));

    expect(await screen.findByText("Incorrect email or password")).toBeInTheDocument();
    expect(currentUrl(router)).toBe("/login");
    expect(screen.getByRole("button", { name: "Sign in" })).toBeEnabled();
  });

  it("fills the form from a demo account in demo mode", async () => {
    fakeApi.on(
      "GET",
      "/api/v1/meta",
      meta({
        demo_mode: true,
        version: "9.9.9",
        demo_accounts: [{ email: "clerk@demo.test", password: "demo-password", name: "Demo Clerk", role: "clerk" }],
      }),
    );
    const { user } = renderRoute(<LoginPage />, { path: "/login" });

    await user.click(await screen.findByRole("button", { name: /Demo Clerk/ }));
    expect(screen.getByLabelText("Email")).toHaveValue("clerk@demo.test");
    expect(screen.getByLabelText("Password")).toHaveValue("demo-password");
    expect(screen.getByText(/v9\.9\.9/)).toBeInTheDocument();
  });

  it("hides demo accounts outside demo mode", async () => {
    renderRoute(<LoginPage />, { path: "/login" });
    await waitFor(() => expect(fakeApi.calls("/api/v1/meta")).toHaveLength(1));
    expect(screen.queryByText("Demo accounts")).not.toBeInTheDocument();
  });

  it("sends a signed-in user straight on", async () => {
    const { router } = renderRoute(<LoginPage />, { path: "/login", user: USERS.viewer });
    await waitFor(() => expect(currentUrl(router)).toBe("/"));
  });
});
