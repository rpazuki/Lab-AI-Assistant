"use client";

import { useState } from "react";

import { PanelFrame } from "@/components/ui/CollapsiblePanel";
import { Alert, Button, Field, Input, StateChip } from "@/components/ui/primitives";
import { SortHeader, TableSearch } from "@/components/ui/table";
import { ApiError, assistedUpload, bulkImport, type BulkImportItem } from "@/lib/api";
import { useTable } from "@/lib/useTable";
import type { AcquisitionPlan } from "@/types";

/** Files the API accepts in one request; a bigger drop is sent in turns. */
const BATCH = 200;

/** What the access basis decides: a licensed copy is archived, not used (ADR-0031). */
export const ACCESS_BASIS_INFO =
  "A licensed copy (a subscription's, such as institutional_subscription_copy) is archived: " +
  "kept, and not parsed, searched or sent to a model. Use open_access_copy for an open-access paper.";

/**
 * Bytes sent in one request. The gateway in front of the API refuses a larger
 * request outright (50 MB on the lab server), with a page of its own the client
 * cannot read, so a drop is split by size as well as by count, leaving room for
 * the form around the files.
 */
const REQUEST_BYTES = 40 * 1024 * 1024;

/** The drop in requests: in order, each under both limits; a big file goes alone. */
export function batches(files: File[], maxFiles = BATCH, maxBytes = REQUEST_BYTES): File[][] {
  const out: File[][] = [];
  let current: File[] = [];
  let bytes = 0;
  for (const file of files) {
    if (current.length > 0 && (current.length >= maxFiles || bytes + file.size > maxBytes)) {
      out.push(current);
      current = [];
      bytes = 0;
    }
    current.push(file);
    bytes += file.size;
  }
  if (current.length > 0) out.push(current);
  return out;
}

function megabytes(bytes: number): string {
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

/**
 * Whether a refused request may be one file's fault, so trying its files one at
 * a time finds which. Too large, a server or gateway failure, or a dropped
 * connection (a gateway often cuts an oversized upload off mid-send) may be; a
 * refusal of the whole request, such as a missing attestation, an expired
 * session or a missing permission, is the same for every file and is not.
 */
function mayBeOneFile(caught: unknown): boolean {
  if (!(caught instanceof ApiError)) return true;
  return caught.status === 413 || caught.status >= 500;
}

/** Why one file did not get through, in words that say what to do. */
function fileFailure(file: File, caught: unknown): string {
  const size = megabytes(file.size);
  if (caught instanceof ApiError && caught.status === 413) {
    return (
      `This file is ${size}, more than the server's gateway accepts in one upload. ` +
      "Compress the PDF, or ask the operator to raise the gateway's upload limit."
    );
  }
  if (!(caught instanceof ApiError)) {
    const reason = caught instanceof Error ? caught.message : String(caught);
    return (
      `The upload did not get through (${reason}). If the connection is fine, this ` +
      `${size} file may be over the gateway's upload limit.`
    );
  }
  return caught.message;
}

function failedRow(file: File, detail: string): BulkImportItem {
  return {
    filename: file.name,
    outcome: "failed",
    identifiers: [],
    plan_id: null,
    work_id: null,
    asset_id: null,
    parse_task_id: null,
    detail,
  };
}

/**
 * Drop many PDFs; each is matched to the acquisition waiting for it.
 *
 * Matching is by DOI, PMID or PMCID in the file name or on the first page, never
 * by title, and a file that could belong to two acquisitions is left for a
 * person. "Check matches" stores nothing; "Import" sends every clear match
 * through the same checks as a single upload. After a check, "Import the matched"
 * sends only the files it matched, and the rest keep their rows. A file that did
 * not match can be assigned to a waiting acquisition by hand, here.
 */
export function BulkImport({
  waiting,
  onImported,
  embedded = false,
}: {
  waiting: AcquisitionPlan[];
  onImported: () => void;
  /** Shown inside the acquisition queue's bulk action rather than as its own panel. */
  embedded?: boolean;
}) {
  const [files, setFiles] = useState<File[]>([]);
  const [accessBasis, setAccessBasis] = useState("institutional_subscription_copy");
  const [attestation, setAttestation] = useState("");
  const [results, setResults] = useState<BulkImportItem[] | null>(null);
  const [dryRun, setDryRun] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [dragging, setDragging] = useState(false);
  const [progress, setProgress] = useState<{ done: number; total: number } | null>(null);

  function choose(list: FileList | null) {
    const pdfs = Array.from(list ?? []).filter(
      (file) => file.type === "application/pdf" || file.name.toLowerCase().endsWith(".pdf"),
    );
    setFiles(pdfs);
    setResults(null);
    setError(null);
  }

  /**
   * Send `chosen` (every file by default). Rows of files not sent are kept as
   * they were, so importing only the matched leaves the others to assign.
   */
  async function send(dry: boolean, chosen: File[] = files) {
    const kept = (results ?? []).filter(
      (row) => !chosen.some((file) => file.name === row.filename),
    );
    setBusy(true);
    setError(null);
    setResults(null);
    const form = { accessBasis, attestation, dryRun: dry };
    const items: BulkImportItem[] = [];
    let done = 0;
    setProgress({ done, total: chosen.length });
    try {
      for (const batch of batches(chosen)) {
        try {
          items.push(...(await bulkImport(batch, form)).items);
        } catch (caught) {
          if (!mayBeOneFile(caught)) throw caught;
          if (batch.length === 1) {
            items.push(failedRow(batch[0]!, fileFailure(batch[0]!, caught)));
            done += 1;
            setProgress({ done, total: chosen.length });
            continue;
          }
          // Find the file at fault: each on its own, so the others still go through.
          for (const file of batch) {
            try {
              items.push(...(await bulkImport([file], form)).items);
            } catch (alone) {
              if (!mayBeOneFile(alone)) throw alone;
              items.push(failedRow(file, fileFailure(file, alone)));
            }
          }
        }
        done += batch.length;
        setProgress({ done, total: chosen.length });
      }
    } catch (caught) {
      // Refused for every file alike (no attestation, signed out, no permission):
      // say why once, and keep whatever the earlier requests answered.
      setError(
        `${caught instanceof Error ? caught.message : String(caught)}${
          done > 0 ? ` The first ${done} file${done === 1 ? " was" : "s were"} sent before this.` : ""
        }`,
      );
    } finally {
      if (items.length > 0) {
        // In the order the files were chosen, whichever request answered them.
        const byName = new Map([...kept, ...items].map((row) => [row.filename, row]));
        setResults(
          files.flatMap((file) => {
            const row = byName.get(file.name);
            return row ? [row] : [];
          }),
        );
        setDryRun(dry);
        if (!dry) onImported();
      } else if (kept.length > 0) {
        setResults(kept);
      }
      setProgress(null);
      setBusy(false);
    }
  }

  async function assign(item: BulkImportItem, plan: AcquisitionPlan) {
    const file = files.find((candidate) => candidate.name === item.filename);
    if (!file) return;
    try {
      await assistedUpload(plan.plan_id, {
        manifestationId: plan.manifestation_ids[0] ?? "",
        accessBasis,
        attestation,
        file,
      });
      setResults((current) =>
        (current ?? []).map((row) =>
          row === item
            ? { ...row, outcome: "imported", plan_id: plan.plan_id, detail: "assigned by hand" }
            : row,
        ),
      );
      onImported();
    } catch (caught) {
      setResults((current) =>
        (current ?? []).map((row) =>
          row === item
            ? { ...row, detail: caught instanceof Error ? caught.message : "the upload was rejected" }
            : row,
        ),
      );
    }
  }

  const fileTable = useTable(results ?? [], {
    columns: {
      file: (item) => item.filename,
      outcome: (item) => item.outcome,
      identifiers: (item) => item.identifiers.join(" "),
      detail: (item) => item.detail,
    },
    searchText: (item) =>
      `${item.filename} ${item.outcome} ${item.identifiers.join(" ")} ${item.detail ?? ""}`,
  });
  // The files the last check matched, as File objects to send again.
  const matchedFiles = files.filter((file) =>
    (results ?? []).some((row) => row.filename === file.name && row.outcome === "matched"),
  );
  const counts = (results ?? []).reduce<Record<string, number>>((tally, item) => {
    tally[item.outcome] = (tally[item.outcome] ?? 0) + 1;
    return tally;
  }, {});

  return (
    <PanelFrame
      embedded={embedded} title="Import many PDFs" storageKey="collections.import">
      <div className="space-y-4">
        <label
          onDragOver={(event) => {
            event.preventDefault();
            setDragging(true);
          }}
          onDragLeave={() => setDragging(false)}
          onDrop={(event) => {
            event.preventDefault();
            setDragging(false);
            choose(event.dataTransfer.files);
          }}
          className={`flex cursor-pointer flex-col items-center justify-center gap-1 rounded-card border-2 border-dashed px-4 py-6 text-sm transition-colors ${
            dragging ? "border-accent bg-success-lt" : "border-border-strong bg-surface-subtle"
          }`}
        >
          <span className="font-medium text-ink">
            {files.length
              ? `${files.length} PDF${files.length === 1 ? "" : "s"} chosen`
              : "Drop PDFs here, or choose them"}
          </span>
          <span className="text-xs text-muted">
            Each is matched by a DOI, PMID or PMCID in its name or on its first page.
          </span>
          <input
            aria-label="PDF files"
            type="file"
            accept="application/pdf,.pdf"
            multiple
            className="sr-only"
            onChange={(event) => choose(event.target.files)}
          />
        </label>
        <div className="grid gap-3 sm:grid-cols-2">
          <Field label="Access basis" info={ACCESS_BASIS_INFO}>
            <Input value={accessBasis} onChange={(event) => setAccessBasis(event.target.value)} />
          </Field>
          <Field label="Attestation (applies to every file)">
            <Input
              placeholder="How were these copies obtained?"
              value={attestation}
              onChange={(event) => setAttestation(event.target.value)}
            />
          </Field>
        </div>
        <div className="flex flex-wrap gap-2">
          <Button variant="ghost" disabled={busy || files.length === 0} onClick={() => send(true)}>
            Check matches
          </Button>
          <Button disabled={busy || files.length === 0 || !attestation.trim()} onClick={() => send(false)}>
            {busy ? "Working…" : "Import"}
          </Button>
          {dryRun && matchedFiles.length > 0 ? (
            <Button
              disabled={busy || !attestation.trim()}
              onClick={() => send(false, matchedFiles)}
              title="Import only the files the check matched; the others keep their rows"
            >
              Import the {matchedFiles.length} matched
            </Button>
          ) : null}
          {dryRun && matchedFiles.length > 0 && !attestation.trim() ? (
            <span className="self-center text-xs text-muted">
              Fill in the attestation to import.
            </span>
          ) : null}
          {progress ? (
            <span role="status" className="self-center text-xs text-muted">
              {progress.done} of {progress.total} files sent…
            </span>
          ) : null}
        </div>
        {error ? (
          <Alert tone="danger" role="alert">
            {error}
          </Alert>
        ) : null}
        {counts.failed ? (
          <Alert tone="warning" role="alert">
            {counts.failed} file{counts.failed === 1 ? "" : "s"} could not be checked, so nothing
            was stored for {counts.failed === 1 ? "it" : "them"}. Each row marked failed says why;
            the rest of the batch went through.
          </Alert>
        ) : null}
        {results ? (
          <div className="space-y-2">
            <p role="status" className="text-sm text-ink">
              {dryRun ? "Nothing was stored. " : ""}
              {Object.entries(counts)
                .map(([outcome, count]) => `${count} ${outcome}`)
                .join(", ")}
              .
            </p>
            <div className="overflow-x-auto rounded-control border border-border">
              <TableSearch table={fileTable} label="imported files" placeholder="Filter by file, outcome or identifier" />
              <table className="data-table">
                <thead>
                  <tr>
                    <SortHeader table={fileTable} column="file">
                      File
                    </SortHeader>
                    <SortHeader table={fileTable} column="outcome">
                      Outcome
                    </SortHeader>
                    <SortHeader table={fileTable} column="identifiers">
                      Identifiers
                    </SortHeader>
                    <SortHeader table={fileTable} column="detail">
                      Detail
                    </SortHeader>
                  </tr>
                </thead>
                <tbody>
                  {fileTable.rows.map((item) => (
                    <tr key={item.filename}>
                      <td className="max-w-xs break-words text-xs">{item.filename}</td>
                      <td>
                        <StateChip state={item.outcome} kind="bulk_import" />
                      </td>
                      <td className="font-mono text-xs">{item.identifiers.join(" ") || "—"}</td>
                      <td className="text-xs text-muted">
                        {item.detail ?? (item.plan_id ? `plan ${item.plan_id.slice(0, 8)}` : "—")}
                        {!dryRun &&
                        (item.outcome === "unmatched" || item.outcome === "ambiguous") &&
                        waiting.length > 0 ? (
                          <select
                            aria-label={`Assign ${item.filename}`}
                            className="mt-1 block rounded-control border border-border-strong bg-surface px-2 py-1 text-xs text-ink"
                            defaultValue=""
                            onChange={(event) => {
                              const plan = waiting.find((p) => p.plan_id === event.target.value);
                              if (plan) void assign(item, plan);
                            }}
                          >
                            <option value="" disabled>
                              Assign to a waiting acquisition…
                            </option>
                            {waiting.map((plan) => (
                              <option key={plan.plan_id} value={plan.plan_id}>
                                work {plan.work_id.slice(0, 8)} ({plan.status})
                              </option>
                            ))}
                          </select>
                        ) : null}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        ) : null}
      </div>
    </PanelFrame>
  );
}
