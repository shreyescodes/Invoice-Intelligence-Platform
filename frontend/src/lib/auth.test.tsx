import { QueryClientProvider } from "@tanstack/react-query";
import { act, render, renderHook, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { fakeApi, problem } from "@/test/fake-api";
import { USERS } from "@/test/fixtures";
import { newQueryClient, signInAs } from "@/test/render";

import { api, unwrap } from "./api";
import { AuthProvider } from "./auth";
import { useAuth } from "./auth-context";

function wrapper({ children }: { children: ReactNode }) {
  return (
    <QueryClientProvider client={newQueryClient()}>
      <AuthProvider>{children}</AuthProvider>
    </QueryClientProvider>
  );
}

const renderAuth = () => renderHook(() => useAuth(), { wrapper });

afterEach(() => {
  vi.useRealTimers();
});

describe("AuthProvider", () => {
  it("signs in, stores the session and exposes the user's role", async () => {
    fakeApi.on("POST", "/api/v1/auth/token", { access_token: "t-1", token_type: "bearer", expires_in: 3600, user: USERS.approver });
    const { result } = renderAuth();
    expect(result.current.user).toBeNull();
    expect(result.current.hasRole("approver")).toBe(false);

    await act(() => result.current.signIn("approver@example.test", "pw"));

    expect(result.current.user).toEqual(USERS.approver);
    expect(result.current.hasRole("approver", "admin")).toBe(true);
    expect(result.current.hasRole("admin")).toBe(false);
    expect(JSON.parse(localStorage.getItem("iip-session") ?? "{}")).toMatchObject({ token: "t-1", user: USERS.approver });
  });

  it("restores a saved session and uses its token", async () => {
    signInAs(USERS.clerk);
    fakeApi.on("GET", "/api/v1/meta", {});
    const { result } = renderAuth();
    expect(result.current.user).toEqual(USERS.clerk);
    await unwrap(api.GET("/api/v1/meta"));
    expect(fakeApi.calls("/api/v1/meta")[0]?.headers.get("Authorization")).toBe(`Bearer token-${USERS.clerk.id}`);
  });

  it("ignores an expired or unreadable saved session", () => {
    signInAs(USERS.clerk, -1000);
    expect(renderAuth().result.current.user).toBeNull();
    localStorage.setItem("iip-session", "{not json");
    expect(renderAuth().result.current.user).toBeNull();
  });

  it("signs out explicitly and forgets the session", () => {
    signInAs(USERS.admin);
    const { result } = renderAuth();
    act(() => result.current.signOut());
    expect(result.current.user).toBeNull();
    expect(result.current.lastSignOut).toBe("user");
    expect(localStorage.getItem("iip-session")).toBeNull();
  });

  it("signs out with reason 'expired' when the API rejects the token", async () => {
    signInAs(USERS.admin);
    fakeApi.on("GET", "/api/v1/meta", problem(401, "Token expired", "unauthenticated"));
    const { result } = renderAuth();
    await act(() => unwrap(api.GET("/api/v1/meta")).catch(() => undefined));
    expect(result.current.user).toBeNull();
    expect(result.current.lastSignOut).toBe("expired");
  });

  it("signs out when the session runs out", () => {
    vi.useFakeTimers();
    signInAs(USERS.viewer, 60_000);
    const { result } = renderAuth();
    expect(result.current.user).not.toBeNull();
    act(() => vi.advanceTimersByTime(60_001));
    expect(result.current.user).toBeNull();
    expect(result.current.lastSignOut).toBe("expired");
  });

  it("propagates a failed sign-in to the caller", async () => {
    fakeApi.on("POST", "/api/v1/auth/token", problem(401, "Incorrect email or password", "unauthenticated"));
    const { result } = renderAuth();
    await expect(act(() => result.current.signIn("x@example.test", "nope"))).rejects.toThrow("Incorrect email or password");
    expect(result.current.user).toBeNull();
  });
});

describe("useAuth", () => {
  it("must be used inside the provider", () => {
    vi.spyOn(console, "error").mockImplementation(() => undefined);
    expect(() => renderHook(() => useAuth())).toThrow("useAuth must be used inside <AuthProvider>");
  });
});

describe("theme", () => {
  it("toggles between light and dark and remembers the choice", async () => {
    const { useTheme } = await import("./theme");
    function Toggle() {
      const [theme, toggle] = useTheme();
      return <button onClick={toggle}>{theme}</button>;
    }
    const user = userEvent.setup();
    render(<Toggle />);
    expect(screen.getByRole("button")).toHaveTextContent("light");
    await user.click(screen.getByRole("button"));
    await waitFor(() => expect(screen.getByRole("button")).toHaveTextContent("dark"));
    expect(document.documentElement.dataset.theme).toBe("dark");
    expect(localStorage.getItem("iip-theme")).toBe("dark");
    await user.click(screen.getByRole("button"));
    expect(screen.getByRole("button")).toHaveTextContent("light");
  });
});
