import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactElement } from "react";
import { createMemoryRouter, RouterProvider, type RouteObject } from "react-router-dom";
import { Toaster } from "sonner";

import type { User } from "@/lib/api";
import { AuthProvider } from "@/lib/auth";

import { fakeApi } from "./fake-api";
import { meta } from "./fixtures";

/** Store a signed-in session the way AuthProvider does, so it starts authenticated. */
export function signInAs(user: User, expiresInMs = 3_600_000) {
  localStorage.setItem("iip-session", JSON.stringify({ token: `token-${user.id}`, user, expiresAt: Date.now() + expiresInMs }));
}

export function newQueryClient() {
  return new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: Infinity }, mutations: { retry: false } },
  });
}

/**
 * Render a page inside the real providers (React Query, auth, a memory router and the toaster).
 * `path` is the route pattern, `url` the entry to start at. Other paths render a marker so tests can
 * assert where the app navigated to.
 */
export function renderRoute(
  element: ReactElement,
  {
    path = "/",
    url = path,
    user = null,
    children,
  }: {
    path?: string;
    url?: string | { pathname: string; search?: string; state?: unknown };
    user?: User | null;
    children?: RouteObject[];
  } = {},
) {
  if (user) signInAs(user);
  fakeApi.fallback("GET", "/api/v1/meta", meta());
  const client = newQueryClient();
  const router = createMemoryRouter(
    [{ path, element, children }, { path: "*", element: <div data-testid="elsewhere" /> }],
    { initialEntries: [url] },
  );
  const result = render(
    <QueryClientProvider client={client}>
      <AuthProvider>
        <RouterProvider router={router} />
        <Toaster />
      </AuthProvider>
    </QueryClientProvider>,
  );
  return { ...result, router, client, user: userEvent.setup() };
}

/** Where the memory router currently is, as path + query. */
export function currentUrl(router: ReturnType<typeof createMemoryRouter>): string {
  const { pathname, search } = router.state.location;
  return pathname + search;
}
