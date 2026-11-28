import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { BulkImport, batches } from "@/components/BulkImport";
import { ApiError } from "@/lib/api";
import type { AcquisitionPlan } from "@/types";

vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/api")>();
  return { ...actual, bulkImport: vi.fn(), assistedUpload: vi.fn(async () => ({})) };
});

const api = await import("@/lib/api");

const WAITING = {
  plan_id: "plan-0002-aaaa",
  work_id: "work-0002-bbbb",
  status: "assisted",
  routes: ["user_assisted"],
  manifestation_ids: ["man-2"],
  attempts: [],
} as unknown as AcquisitionPlan;

const pdf = (name: string) => new File(["%PDF-1.7"], name, { type: "application/pdf" });

describe("BulkImport", () => {
  beforeEach(() => vi.clearAllMocks());

  it("checks matches without storing anything", async () => {
    vi.mocked(api.bulkImport).mockResolvedValue({
      dry_run: true,
      counts: { matched: 1, unmatched: 1 },
      items: [
        { filename: "10.1234_a.pdf", outcome: "matched", identifiers: ["doi:10.1234/a"], plan_id: "plan-1", work_id: "w1", asset_id: null, parse_task_id: null, detail: null },
        { filename: "notes.pdf", outcome: "unmatched", identifiers: [], plan_id: null, work_id: null, asset_id: null, parse_task_id: null, detail: "no DOI, PMID or PMCID in the file name or first page" },
      ],
    });
    const onImported = vi.fn();
    render(<BulkImport waiting={[WAITING]} onImported={onImported} />);
    await userEvent.upload(screen.getByLabelText("PDF files"), [pdf("10.1234_a.pdf"), pdf("notes.pdf")]);
    expect(screen.getByText("2 PDFs chosen")).toBeInTheDocument();
    // Importing needs an attestation; checking does not.
    expect(screen.getByRole("button", { name: "Import" })).toBeDisabled();

    await userEvent.click(screen.getByRole("button", { name: "Check matches" }));
    expect(vi.mocked(api.bulkImport).mock.calls[0]?.[1]).toMatchObject({ dryRun: true });
    expect(await screen.findByRole("status")).toHaveTextContent("Nothing was stored. 1 matched, 1 unmatched.");
    expect(onImported).not.toHaveBeenCalled();
    // A dry run offers no manual assignment: nothing has been imported yet.
    expect(screen.queryByRole("combobox")).not.toBeInTheDocument();
  });

  it("imports, then lets an unmatched file be assigned by hand", async () => {
    vi.mocked(api.bulkImport).mockResolvedValue({
      dry_run: false,
      counts: { unmatched: 1 },
      items: [
        { filename: "scan.pdf", outcome: "unmatched", identifiers: [], plan_id: null, work_id: null, asset_id: null, parse_task_id: null, detail: "no DOI, PMID or PMCID in the file name or first page" },
      ],
    });
    const onImported = vi.fn();
    render(<BulkImport waiting={[WAITING]} onImported={onImported} />);
    await userEvent.upload(screen.getByLabelText("PDF files"), [pdf("scan.pdf")]);
    await userEvent.type(screen.getByLabelText(/Attestation/), "Library copy");
    await userEvent.click(screen.getByRole("button", { name: "Import" }));
    expect(onImported).toHaveBeenCalledOnce();

    await userEvent.selectOptions(
      await screen.findByRole("combobox", { name: "Assign scan.pdf" }),
      "plan-0002-aaaa",
    );
    expect(api.assistedUpload).toHaveBeenCalledWith(
      "plan-0002-aaaa",
      expect.objectContaining({ manifestationId: "man-2", attestation: "Library copy" }),
    );
    expect(await screen.findByText("assigned by hand")).toBeInTheDocument();
  });

  it("imports only the files a check matched, keeping the others' rows", async () => {
    const row = (filename: string, outcome: "matched" | "unmatched" | "imported", detail: string | null = null) => ({
      filename, outcome, identifiers: [], plan_id: outcome === "unmatched" ? null : "plan-1", work_id: null, asset_id: null, parse_task_id: null, detail,
    });
    vi.mocked(api.bulkImport)
      .mockResolvedValueOnce({
        dry_run: true,
        counts: { matched: 1, unmatched: 1 },
        items: [row("10.1234_a.pdf", "matched"), row("scan.pdf", "unmatched", "no waiting acquisition has these identifiers")],
      })
      .mockResolvedValueOnce({ dry_run: false, counts: { imported: 1 }, items: [row("10.1234_a.pdf", "imported")] });
    const onImported = vi.fn();
    render(<BulkImport waiting={[WAITING]} onImported={onImported} />);
    await userEvent.upload(screen.getByLabelText("PDF files"), [pdf("10.1234_a.pdf"), pdf("scan.pdf")]);
    await userEvent.click(screen.getByRole("button", { name: "Check matches" }));

    const importMatched = await screen.findByRole("button", { name: "Import the 1 matched" });
    // It needs the attestation, like Import.
    expect(importMatched).toBeDisabled();
    expect(screen.getByText("Fill in the attestation to import.")).toBeInTheDocument();
    await userEvent.type(screen.getByLabelText(/Attestation/), "Library copy");
    await userEvent.click(importMatched);

    const [files, form] = vi.mocked(api.bulkImport).mock.calls[1]!;
    expect(files.map((file) => file.name)).toEqual(["10.1234_a.pdf"]);
    expect(form).toMatchObject({ dryRun: false, attestation: "Library copy" });
    expect(await screen.findByText("1 imported, 1 unmatched.")).toBeInTheDocument();
    expect(onImported).toHaveBeenCalledOnce();
    // The unmatched file is still listed, now with its hand assignment.
    expect(screen.getByRole("combobox", { name: "Assign scan.pdf" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Import the/ })).not.toBeInTheDocument();
  });

  it("names the file that did not get through, and why, while the rest go on", async () => {
    const big = new File([new Uint8Array(60 * 1024 * 1024)], "huge-scan.pdf", { type: "application/pdf" });
    const small = pdf("10.1234_a.pdf");
    vi.mocked(api.bulkImport).mockImplementation(async (batch) => {
      if (batch.some((file) => file.name === "huge-scan.pdf")) {
        throw new ApiError({
          type: "about:blank",
          title: "bulk import failed",
          status: 413,
          detail: "The upload is larger than the server's gateway accepts in one request.",
          error_class: "too_large",
        });
      }
      return {
        dry_run: true,
        counts: { matched: 1 },
        items: [
          { filename: "10.1234_a.pdf", outcome: "matched", identifiers: ["doi:10.1234/a"], plan_id: "plan-1", work_id: "w1", asset_id: null, parse_task_id: null, detail: null },
        ],
      };
    });
    render(<BulkImport waiting={[WAITING]} onImported={vi.fn()} />);
    await userEvent.upload(screen.getByLabelText("PDF files"), [small, big]);
    await userEvent.click(screen.getByRole("button", { name: "Check matches" }));

    expect(await screen.findByText(/1 file could not be checked/)).toBeInTheDocument();
    expect(screen.getByText(/This file is 60.0 MB, more than the server's gateway accepts/)).toBeInTheDocument();
    expect(screen.getByText("huge-scan.pdf")).toBeInTheDocument();
    expect(screen.getByText("Nothing was stored. 1 matched, 1 failed.")).toBeInTheDocument();
    // The big file went in a request of its own: the small one was never held back.
    expect(vi.mocked(api.bulkImport).mock.calls.map((call) => call[0].map((f) => f.name))).toEqual([
      ["10.1234_a.pdf"],
      ["huge-scan.pdf"],
    ]);
  });

  it("finds the failing file inside a refused batch by trying each alone", async () => {
    vi.mocked(api.bulkImport).mockImplementation(async (batch) => {
      if (batch.some((file) => file.name === "broken.pdf")) {
        throw new ApiError({
          type: "about:blank",
          title: "bulk import failed",
          status: 500,
          detail: "The server failed unexpectedly while handling this request. It is in the API log under reference abc123.",
          error_class: "internal",
        });
      }
      return {
        dry_run: true,
        counts: { unmatched: batch.length },
        items: batch.map((file) => ({
          filename: file.name, outcome: "unmatched" as const, identifiers: [], plan_id: null, work_id: null, asset_id: null, parse_task_id: null, detail: "no DOI, PMID or PMCID in the file name or first page",
        })),
      };
    });
    render(<BulkImport waiting={[WAITING]} onImported={vi.fn()} />);
    await userEvent.upload(screen.getByLabelText("PDF files"), [pdf("a.pdf"), pdf("broken.pdf"), pdf("c.pdf")]);
    await userEvent.click(screen.getByRole("button", { name: "Check matches" }));

    expect(await screen.findByText(/reference abc123/)).toBeInTheDocument();
    expect(screen.getByText("Nothing was stored. 2 unmatched, 1 failed.")).toBeInTheDocument();
    // One refused request of three, then each file alone.
    expect(api.bulkImport).toHaveBeenCalledTimes(4);
  });

  it("says once why the whole request was refused", async () => {
    vi.mocked(api.bulkImport).mockRejectedValue(
      new ApiError({
        type: "about:blank",
        title: "bulk import failed",
        status: 403,
        detail: "you may not upload assets in this workspace",
        error_class: "policy_blocked",
      }),
    );
    render(<BulkImport waiting={[WAITING]} onImported={vi.fn()} />);
    await userEvent.upload(screen.getByLabelText("PDF files"), [pdf("a.pdf"), pdf("b.pdf")]);
    await userEvent.click(screen.getByRole("button", { name: "Check matches" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("you may not upload assets in this workspace");
    // Not retried file by file: the refusal is the same for every file.
    expect(api.bulkImport).toHaveBeenCalledTimes(1);
  });
});

describe("batches", () => {
  const sized = (name: string, megabytes: number) =>
    ({ name, size: megabytes * 1024 * 1024 }) as File;

  it("splits by size as well as by count, and keeps the order", () => {
    const files = [sized("a", 15), sized("b", 15), sized("c", 15), sized("d", 70), sized("e", 1)];
    expect(batches(files).map((batch) => batch.map((file) => file.name))).toEqual([
      ["a", "b"],
      ["c"],
      ["d"],
      ["e"],
    ]);
    expect(batches([sized("a", 1), sized("b", 1), sized("c", 1)], 2).map((b) => b.length)).toEqual([2, 1]);
  });
});
