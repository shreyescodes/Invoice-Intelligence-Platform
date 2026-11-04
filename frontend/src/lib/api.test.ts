import { afterEach, describe, expect, it, vi } from "vitest";

import { fakeApi, json, problem } from "@/test/fake-api";

import { api, ApiError, fetchDocument, fetchPreview, login, setAccessToken, setUnauthorizedHandler, unwrap, uploadInvoice } from "./api";

afterEach(() => {
  setAccessToken(null);
  setUnauthorizedHandler(null);
});

describe("unwrap", () => {
  it("returns the body of a successful response", async () => {
    fakeApi.on("GET", "/api/v1/meta", { version: "1.2.3" });
    await expect(unwrap(api.GET("/api/v1/meta"))).resolves.toMatchObject({ version: "1.2.3" });
  });

  it("turns a problem response into an ApiError with its code, detail and extra", async () => {
    fakeApi.on("POST", "/api/v1/invoices/:id/approve", problem(403, "Invoices above 1,000,000 need an administrator's approval", "forbidden", { rule: "above_approver_limit" }));
    const error = await unwrap(
      api.POST("/api/v1/invoices/{invoice_id}/approve", { params: { path: { invoice_id: "inv-1" } }, body: { comment: null } }),
    ).catch((e: unknown) => e);
    expect(error).toBeInstanceOf(ApiError);
    expect(error).toMatchObject({
      status: 403,
      code: "forbidden",
      message: "Invoices above 1,000,000 need an administrator's approval",
      extra: { rule: "above_approver_limit" },
    });
  });

  it("falls back to the status text when the error body isn't a problem", async () => {
    fakeApi.on("GET", "/api/v1/meta", new Response("upstream timeout", { status: 502, statusText: "Bad Gateway" }));
    await expect(unwrap(api.GET("/api/v1/meta"))).rejects.toMatchObject({ status: 502, code: "error", message: "Bad Gateway" });
  });
});

describe("authentication", () => {
  it("sends the bearer token on API calls once one is set", async () => {
    fakeApi.on("GET", "/api/v1/meta", {});
    await unwrap(api.GET("/api/v1/meta"));
    setAccessToken("secret-token");
    await unwrap(api.GET("/api/v1/meta"));
    const [anonymous, authenticated] = fakeApi.calls("/api/v1/meta");
    expect(anonymous?.headers.get("Authorization")).toBeNull();
    expect(authenticated?.headers.get("Authorization")).toBe("Bearer secret-token");
  });

  it("reports a rejected token, but not a 401 for an anonymous request", async () => {
    const onUnauthorized = vi.fn();
    setUnauthorizedHandler(onUnauthorized);
    fakeApi.on("GET", "/api/v1/meta", problem(401, "Not authenticated", "unauthenticated"));
    fakeApi.on("GET", "/api/v1/invoices/:id/document", problem(401, "Not authenticated", "unauthenticated"));

    await unwrap(api.GET("/api/v1/meta")).catch(() => undefined);
    expect(onUnauthorized).not.toHaveBeenCalled();

    setAccessToken("expired-token");
    await unwrap(api.GET("/api/v1/meta")).catch(() => undefined);
    await fetchDocument("inv-1").catch(() => undefined);
    expect(onUnauthorized).toHaveBeenCalledTimes(2);
  });

  it("logs in with a form-encoded password grant", async () => {
    fakeApi.on("POST", "/api/v1/auth/token", { access_token: "t", token_type: "bearer", expires_in: 3600, user: { id: "u" } });
    const result = await login("approver@example.test", "correct-horse-battery");
    expect(result.access_token).toBe("t");
    expect(fakeApi.calls("/api/v1/auth/token")[0]?.body).toEqual({
      username: "approver@example.test",
      password: "correct-horse-battery",
      grant_type: "password",
    });
  });

  it("surfaces a failed login as an ApiError", async () => {
    fakeApi.on("POST", "/api/v1/auth/token", problem(401, "Incorrect email or password", "unauthenticated"));
    await expect(login("x@example.test", "wrong")).rejects.toMatchObject({ status: 401, message: "Incorrect email or password" });
  });
});

describe("documents", () => {
  it("uploads the file as multipart form data", async () => {
    fakeApi.on("POST", "/api/v1/invoices", json({ id: "inv-9", status: "received" }, 202));
    const file = new File(["%PDF-1.7"], "invoice.pdf", { type: "application/pdf" });
    await expect(uploadInvoice(file)).resolves.toMatchObject({ id: "inv-9" });
    const body = fakeApi.calls("/api/v1/invoices", "POST")[0]?.body as FormData;
    expect((body.get("file") as File).name).toBe("invoice.pdf");
  });

  it("reads the page count of a preview from the response header", async () => {
    fakeApi.on("GET", "/api/v1/invoices/:id/preview", new Response("png", { headers: { "X-Page-Count": "3" } }));
    const preview = await fetchPreview("inv-1", 2);
    expect(preview.pages).toBe(3);
    expect(fakeApi.calls("/api/v1/invoices/inv-1/preview")[0]?.query.get("page")).toBe("2");
  });

  it("treats a missing or invalid page count as one page", async () => {
    fakeApi.on("GET", "/api/v1/invoices/:id/preview", new Response("png"));
    await expect(fetchPreview("inv-1")).resolves.toMatchObject({ pages: 1 });
  });

  it("downloads the original document", async () => {
    fakeApi.on("GET", "/api/v1/invoices/:id/document", new Response("%PDF", { headers: { "Content-Type": "application/pdf" } }));
    const blob = await fetchDocument("inv-1");
    expect(await blob.text()).toBe("%PDF");
  });
});
