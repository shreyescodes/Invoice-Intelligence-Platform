/**
 * An in-memory stand-in for the backend. Tests register responses per route and can inspect every
 * request the app made. Unregistered routes answer 501, so a missing stub fails loudly.
 */

export interface RecordedRequest {
  method: string;
  path: string;
  query: URLSearchParams;
  headers: Headers;
  body: unknown;
}

type Reply = Response | Promise<Response>;
type Handler = (request: RecordedRequest, params: Record<string, string>) => Reply | unknown;

interface Route {
  method: string;
  pattern: RegExp;
  names: string[];
  handler: Handler;
}

export function json(body: unknown, status = 200, headers: Record<string, string> = {}): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json", ...headers },
  });
}

/** An RFC 9457 problem response, as the API sends for every error. */
export function problem(status: number, detail: string, code = "error", extra?: Record<string, unknown>): Response {
  return json({ type: "about:blank", title: "Error", status, detail, code, ...(extra ? { extra } : {}) }, status);
}

async function readBody(body: BodyInit | null | undefined, request: Request | null): Promise<unknown> {
  if (request) {
    const type = request.headers.get("Content-Type") ?? "";
    if (type.includes("multipart/form-data")) return request.formData();
    const text = await request.text();
    if (!text) return undefined;
    try {
      return JSON.parse(text);
    } catch {
      return Object.fromEntries(new URLSearchParams(text));
    }
  }
  if (body instanceof FormData) return body;
  if (body instanceof URLSearchParams) return Object.fromEntries(body);
  if (typeof body === "string") {
    try {
      return JSON.parse(body);
    } catch {
      return body;
    }
  }
  return body ?? undefined;
}

class FakeApi {
  private routes: Route[] = [];
  readonly requests: RecordedRequest[] = [];

  reset() {
    this.routes = [];
    this.requests.length = 0;
  }

  /** Register a response. `path` may contain `:params`; `reply` is a body (sent as 200 JSON), a Response, or a function. */
  on(method: string, path: string, reply: Handler | Response | object | null) {
    // Later registrations win, so a test can override a default.
    this.routes.unshift(this.route(method, path, reply));
    return this;
  }

  /** Register a response that any `on()` registration for the same route takes precedence over. */
  fallback(method: string, path: string, reply: Handler | Response | object | null) {
    this.routes.push(this.route(method, path, reply));
    return this;
  }

  private route(method: string, path: string, reply: Handler | Response | object | null): Route {
    const names: string[] = [];
    const source = path.replace(/:(\w+)/g, (_, name: string) => {
      names.push(name);
      return "([^/]+)";
    });
    const handler: Handler =
      typeof reply === "function" ? (reply as Handler) : reply instanceof Response ? () => reply.clone() : () => reply;
    return { method: method.toUpperCase(), pattern: new RegExp(`^${source}$`), names, handler };
  }

  /** Requests to a path (without the query string), optionally filtered by method. */
  calls(path: string, method?: string): RecordedRequest[] {
    return this.requests.filter((r) => r.path === path && (!method || r.method === method.toUpperCase()));
  }

  async handle(input: RequestInfo | URL, init?: RequestInit): Promise<Response> {
    const request = input instanceof Request ? input : null;
    const url = new URL(request ? request.url : String(input), location.origin);
    const method = (request?.method ?? init?.method ?? "GET").toUpperCase();
    const headers = new Headers(request ? request.headers : init?.headers);
    const recorded: RecordedRequest = {
      method,
      path: url.pathname,
      query: url.searchParams,
      headers,
      body: await readBody(init?.body, request),
    };
    this.requests.push(recorded);

    for (const route of this.routes) {
      if (route.method !== method) continue;
      const match = route.pattern.exec(url.pathname);
      if (!match) continue;
      const params = Object.fromEntries(route.names.map((name, i) => [name, decodeURIComponent(match[i + 1] ?? "")]));
      const result = await route.handler(recorded, params);
      return result instanceof Response ? result : json(result);
    }
    return problem(501, `No fake response for ${method} ${url.pathname}`, "not_stubbed");
  }
}

export const fakeApi = new FakeApi();
