import "@testing-library/jest-dom/vitest";
import { cleanup, configure } from "@testing-library/react";
import { afterEach, beforeEach } from "vitest";

import { fakeApi } from "./fake-api";

// Lazy-loaded pages and the chart library can take more than the default 1 s to load on a busy CI runner.
configure({ asyncUtilTimeout: 5000 });

// The API client resolves paths against the page (baseUrl ""), like the browser does. Node's Request
// needs an absolute URL, so resolve relative ones against the test page's origin.
const NativeRequest = globalThis.Request;
globalThis.Request = class extends NativeRequest {
  constructor(input: RequestInfo | URL, init?: RequestInit) {
    super(typeof input === "string" && input.startsWith("/") ? new URL(input, location.origin).href : input, init);
  }
} as typeof Request;

// Installed before any test module imports the API client, which captures `fetch` when it is created.
globalThis.fetch = (input, init) => fakeApi.handle(input, init);

// jsdom has no <dialog> modal support and no ResizeObserver (used by the charts).
if (!HTMLDialogElement.prototype.showModal) {
  HTMLDialogElement.prototype.showModal = function showModal(this: HTMLDialogElement) {
    this.setAttribute("open", "");
  };
  HTMLDialogElement.prototype.close = function close(this: HTMLDialogElement) {
    this.removeAttribute("open");
    this.dispatchEvent(new Event("close"));
  };
}
globalThis.ResizeObserver ??= class {
  observe() {}
  unobserve() {}
  disconnect() {}
};

beforeEach(() => {
  fakeApi.reset();
  localStorage.clear();
  delete document.documentElement.dataset.theme;
});

afterEach(() => {
  cleanup();
});
