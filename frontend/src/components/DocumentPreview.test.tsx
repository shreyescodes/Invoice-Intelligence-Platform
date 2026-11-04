import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { fakeApi, problem } from "@/test/fake-api";

import { DocumentPreview } from "./DocumentPreview";

describe("DocumentPreview", () => {
  it("renders every page the API reports", async () => {
    fakeApi.on("GET", "/api/v1/invoices/:id/preview", new Response("png", { headers: { "X-Page-Count": "3" } }));
    render(<DocumentPreview invoiceId="inv-1" fileName="kaveri.pdf" />);
    expect(screen.getByText("Rendering document…")).toBeInTheDocument();

    expect(await screen.findByAltText("kaveri.pdf, page 3")).toBeInTheDocument();
    expect(screen.getAllByRole("img")).toHaveLength(3);
    expect(screen.getByText("· 3 pages")).toBeInTheDocument();
    expect(fakeApi.calls("/api/v1/invoices/inv-1/preview").map((c) => c.query.get("page"))).toEqual(["1", "2", "3"]);
  });

  it("explains when the preview can't be rendered", async () => {
    fakeApi.on("GET", "/api/v1/invoices/:id/preview", problem(422, "The document could not be rendered"));
    render(<DocumentPreview invoiceId="inv-1" fileName="broken.pdf" />);
    expect(await screen.findByText("Preview unavailable")).toBeInTheDocument();
    expect(screen.getByText("The document could not be rendered")).toBeInTheDocument();
  });

  it("downloads the original file", async () => {
    fakeApi.on("GET", "/api/v1/invoices/:id/preview", new Response("png"));
    fakeApi.on("GET", "/api/v1/invoices/:id/document", new Response("%PDF", { headers: { "Content-Type": "application/pdf" } }));
    const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => undefined);
    render(<DocumentPreview invoiceId="inv-1" fileName="kaveri.pdf" />);

    await userEvent.setup().click(screen.getByRole("button", { name: "Original" }));

    await waitFor(() => expect(click).toHaveBeenCalledTimes(1));
    const link = click.mock.contexts[0] as HTMLAnchorElement;
    expect(link.download).toBe("kaveri.pdf");
    expect(fakeApi.calls("/api/v1/invoices/inv-1/document")).toHaveLength(1);
  });
});
