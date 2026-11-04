import { fireEvent, screen, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { fakeApi, json, problem } from "@/test/fake-api";
import { USERS } from "@/test/fixtures";
import { currentUrl, renderRoute } from "@/test/render";

import { UploadDialog } from "./UploadDialog";

const pdf = (name = "invoice.pdf", size = 1024) => new File([new Uint8Array(size)], name, { type: "application/pdf" });

function renderDialog() {
  const onClose = vi.fn();
  const view = renderRoute(<UploadDialog open onClose={onClose} />, { user: USERS.clerk });
  return { ...view, onClose, input: screen.getByTestId("upload-input") };
}

function item(name: string) {
  return screen.getByText(name).closest("li")!;
}

describe("UploadDialog", () => {
  it("uploads each file and links to the queued invoice", async () => {
    fakeApi.on("POST", "/api/v1/invoices", json({ id: "inv-new", status: "received" }, 202));
    const { user, input, router, onClose } = renderDialog();

    await user.upload(input, [pdf("a.pdf"), pdf("b.pdf")]);

    expect(await within(item("a.pdf")).findByText("Queued for processing")).toBeInTheDocument();
    expect(await within(item("b.pdf")).findByText("Queued for processing")).toBeInTheDocument();
    expect(fakeApi.calls("/api/v1/invoices", "POST")).toHaveLength(2);

    await user.click(within(item("a.pdf")).getByRole("link", { name: "View" }));
    expect(currentUrl(router)).toBe("/invoices/inv-new");
    expect(onClose).toHaveBeenCalled();
  });

  it("links a duplicate to the invoice that was already uploaded", async () => {
    fakeApi.on("POST", "/api/v1/invoices", problem(409, "This document has already been uploaded", "conflict", { invoice_id: "inv-old" }));
    const { user, input } = renderDialog();
    await user.upload(input, pdf("dup.pdf"));
    const row = item("dup.pdf");
    expect(await within(row).findByText("Already uploaded")).toBeInTheDocument();
    expect(within(row).getByRole("link", { name: "View" })).toHaveAttribute("href", "/invoices/inv-old");
  });

  it("shows why an upload failed", async () => {
    fakeApi.on("POST", "/api/v1/invoices", problem(415, "Only PDF, PNG and JPEG invoices are supported", "unsupported_media_type"));
    const { user, input } = renderDialog();
    await user.upload(input, pdf("scan.pdf"));
    expect(await within(item("scan.pdf")).findByText("Only PDF, PNG and JPEG invoices are supported")).toBeInTheDocument();
  });

  it("rejects files over 15 MB without uploading them", async () => {
    const { user, input } = renderDialog();
    await user.upload(input, pdf("huge.pdf", 15 * 1024 * 1024 + 1));
    expect(within(item("huge.pdf")).getByText("Larger than 15 MB")).toBeInTheDocument();
    expect(fakeApi.calls("/api/v1/invoices", "POST")).toHaveLength(0);
  });

  it("accepts dropped files", async () => {
    fakeApi.on("POST", "/api/v1/invoices", json({ id: "inv-drop" }, 202));
    renderDialog();
    const zone = screen.getByText("Drop invoice files here").parentElement!;
    fireEvent.dragOver(zone);
    expect(zone).toHaveClass("border-accent");
    fireEvent.dragLeave(zone);
    expect(zone).not.toHaveClass("border-accent");
    fireEvent.drop(zone, { dataTransfer: { files: [pdf("dropped.pdf")] } });
    expect(await within(item("dropped.pdf")).findByText("Queued for processing")).toBeInTheDocument();
  });

  it("closes and clears the list", async () => {
    fakeApi.on("POST", "/api/v1/invoices", json({ id: "inv-x" }, 202));
    const { user, input, onClose } = renderDialog();
    expect(screen.getByRole("button", { name: "Cancel" })).toBeInTheDocument();
    await user.upload(input, pdf("x.pdf"));
    await user.click(screen.getByRole("button", { name: "Done" }));
    expect(onClose).toHaveBeenCalledTimes(1);
    expect(screen.queryByText("x.pdf")).not.toBeInTheDocument();
  });
});
