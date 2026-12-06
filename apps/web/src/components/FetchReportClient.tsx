"use client";

/**
 * The fetch report: where every included paper's fetch stands, and why.
 *
 * One panel per status (fetched, archived, abstract only, waiting for an upload,
 * planned, failed), each folding to its title bar and remembering it on this
 * browser: what the status means and where it leaves the paper in Ask,
 * then the latest answers its sources gave, each with the sites that gave it,
 * what they said, and what can be done. Above them, what needs a press of Fetch
 * included papers now; below, the publishers behind the papers still without a
 * full text. Every count is over the whole workspace, recounted on refresh.
 */

import { useCallback, useState } from "react";

import { watchSweep } from "@/components/CollectionsClient";
import { CollapsiblePanel } from "@/components/ui/CollapsiblePanel";
import { InfoTip } from "@/components/ui/InfoTip";
import { LiveStatus } from "@/components/ui/LiveStatus";
import { Alert, Button, Empty, StateChip, rowList } from "@/components/ui/primitives";
import { SortHeader } from "@/components/ui/table";
import { fetchIncluded, fetchReport } from "@/lib/api";
import {
  OUTCOME_ACTIONS,
  OUTCOME_LABELS,
  STATUS_TITLES,
  inAsk,
  publisherOf,
  statusActions,
} from "@/lib/fetchReport";
import { describeStatus } from "@/lib/statuses";
import { useLiveRefresh } from "@/lib/useLiveRefresh";
import { useTable } from "@/lib/useTable";
import { utcWhen } from "@/lib/when";
import type { FetchReason, FetchReport, FetchStatusReport } from "@/types";

const n = (value: number | undefined) => (value ?? 0).toLocaleString();
const share = (part: number, whole: number) =>
  whole > 0 ? `${Math.round((part / whole) * 1000) / 10}%` : "—";

function Figures({ items }: { items: { label: string; value: string; note?: string }[] }) {
  return (
    <dl className="grid grid-cols-2 gap-3 sm:grid-cols-4">
      {items.map((item) => (
        <div key={item.label} className="rounded-control border border-border px-3 py-2">
          <dt className="text-xs text-muted">{item.label}</dt>
          <dd className="text-lg font-semibold tabular-nums text-heading">{item.value}</dd>
          {item.note ? <dd className="text-xs text-muted">{item.note}</dd> : null}
        </div>
      ))}
    </dl>
  );
}

/** One answer the sources gave: how many, where, in their words, and what to do. */
function Reason({ reason, of }: { reason: FetchReason; of: number }) {
  const label = OUTCOME_LABELS[reason.outcome] ?? reason.outcome.replace(/_/g, " ");
  const meaning =
    reason.outcome === "none"
      ? "The plan had no route a source could be asked on."
      : describeStatus("acquisition_outcome", reason.outcome);
  const action = OUTCOME_ACTIONS[reason.outcome];
  return (
    <li className="space-y-1.5 px-5 py-3 text-sm">
      <div className="flex items-center gap-3">
        <span className="flex w-72 shrink-0 items-center gap-1 font-medium text-ink">
          {label}
          {meaning ? <InfoTip label={`What "${label}" means`}>{meaning}</InfoTip> : null}
        </span>
        <span className="h-2.5 flex-1 overflow-hidden rounded-full bg-clouds" aria-hidden>
          <span
            className="block h-full rounded-full bg-accent"
            style={{ width: `${of ? (reason.count / of) * 100 : 0}%` }}
          />
        </span>
        <span className="w-20 text-right text-xs tabular-nums text-ink">{n(reason.count)}</span>
        <span className="w-14 text-right text-xs tabular-nums text-muted">
          {share(reason.count, of)}
        </span>
      </div>
      {reason.hosts.length > 0 ? (
        <p className="text-xs text-muted">
          <span className="font-medium text-ink">Sites: </span>
          {reason.hosts.map((host, index) => (
            <span key={host.host}>
              {index > 0 ? ", " : ""}
              <span className="font-mono">{host.host}</span> ({n(host.count)})
            </span>
          ))}
        </p>
      ) : null}
      {reason.notes.length > 0 ? (
        <ul className="space-y-0.5 text-xs text-muted" aria-label={`What the sources said: ${label}`}>
          {reason.notes.map((note) => (
            <li key={note.note}>
              “{note.note}” <span className="tabular-nums">({n(note.count)})</span>
            </li>
          ))}
        </ul>
      ) : null}
      {reason.outcome !== "acquired" && reason.count > reason.by_current_fetcher ? (
        <p className="text-xs text-muted">
          {n(reason.count - reason.by_current_fetcher)} were last asked by an earlier version of
          the fetcher.
        </p>
      ) : null}
      {action && reason.outcome !== "acquired" ? (
        <p className="text-xs text-ink">
          <span className="font-medium">What can be done: </span>
          {action}
        </p>
      ) : null}
    </li>
  );
}

function StatusPanel({ status, report }: { status: FetchStatusReport; report: FetchReport }) {
  const title = STATUS_TITLES[status.status] ?? status.status;
  const actions = statusActions(status, report);
  return (
    <CollapsiblePanel
      title={title}
      storageKey={`fetch-report.${status.status}`}
      flush
      count={
        <>
          <StateChip state={status.status} kind="acquisition" />
          <span className="text-sm tabular-nums text-ink">
            {n(status.count)} papers · {share(status.count, report.total)}
          </span>
        </>
      }
    >
      <div className="space-y-2 px-5 py-3 text-sm">
        <p className="text-ink">{describeStatus("acquisition", status.status)}</p>
        <p className="text-muted">{inAsk(status)}</p>
        {actions.length > 0 ? (
          <div>
            <p className="font-medium text-heading">What can be done</p>
            <ul className="list-disc space-y-0.5 pl-5 text-ink">
              {actions.map((action) => (
                <li key={action}>{action}</li>
              ))}
            </ul>
          </div>
        ) : null}
      </div>
      {status.reasons.length > 0 && status.status !== "acquired" ? (
        <div className="border-t border-border">
          <p className="px-5 pt-3 text-xs font-semibold text-heading">
            Why: the latest answer their sources gave
          </p>
          <ol className={rowList} aria-label={`Why papers are ${title.toLowerCase()}`}>
            {status.reasons.map((reason) => (
              <Reason key={reason.outcome} reason={reason} of={status.count} />
            ))}
          </ol>
        </div>
      ) : null}
    </CollapsiblePanel>
  );
}

type Publisher = FetchReport["publishers"][number];

function Publishers({ rows }: { rows: Publisher[] }) {
  const table = useTable(rows, {
    columns: {
      prefix: (row: Publisher) => row.prefix,
      publisher: (row: Publisher) => publisherOf(row.prefix),
      count: (row: Publisher) => row.count,
      partial: (row: Publisher) => row.by_status.partial ?? 0,
      assisted: (row: Publisher) => row.by_status.assisted ?? 0,
      archived: (row: Publisher) => row.by_status.archived ?? 0,
    },
    defaultSort: { key: "count", direction: "desc" },
  });
  if (rows.length === 0) return <Empty>Every paper with a DOI has its full text.</Empty>;
  return (
    <div className="overflow-x-auto rounded-control border border-border">
      <table className="data-table" aria-label="Publishers of papers without a full text">
        <thead>
          <tr>
            <SortHeader table={table} column="prefix">
              DOI prefix
            </SortHeader>
            <SortHeader table={table} column="publisher">
              Publisher
            </SortHeader>
            <SortHeader table={table} column="count" numeric>
              Papers
            </SortHeader>
            <SortHeader table={table} column="partial" numeric>
              Abstract only
            </SortHeader>
            <SortHeader table={table} column="assisted" numeric>
              Waiting for an upload
            </SortHeader>
            <SortHeader table={table} column="archived" numeric>
              Archived
            </SortHeader>
          </tr>
        </thead>
        <tbody>
          {table.rows.map((row) => (
            <tr key={row.prefix}>
              <td className="font-mono text-xs">{row.prefix}</td>
              <td>{publisherOf(row.prefix)}</td>
              <td className="numeric">{n(row.count)}</td>
              <td className="numeric">{n(row.by_status.partial)}</td>
              <td className="numeric">{n(row.by_status.assisted)}</td>
              <td className="numeric">{n(row.by_status.archived)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export function FetchReportClient() {
  const [report, setReport] = useState<FetchReport | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [queuing, setQueuing] = useState(false);

  const refresh = useCallback(async () => {
    try {
      setReport(await fetchReport());
      setError(null);
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : "the report could not be loaded");
    }
  }, []);
  const live = useLiveRefresh(refresh, { active: queuing, idleMs: 60_000 });

  async function fetchNow() {
    setQueuing(true);
    setNotice(null);
    try {
      const sweep = await fetchIncluded();
      setNotice("Queued: every fetch worth trying again is being put back in the queue.");
      setNotice(await watchSweep(sweep.task_id));
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : "fetching was not queued");
    } finally {
      setQueuing(false);
      live.kick();
    }
  }

  if (error && !report) {
    return (
      <Alert tone="danger" role="alert">
        {error}
      </Alert>
    );
  }
  if (!report) return <p className="text-sm text-muted">Loading…</p>;

  const needsPress = report.planned.stale + report.planned.no_task + report.europe_pmc.waiting;

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-2 text-xs text-muted">
        <span>
          Fetcher {report.fetcher_version}
          {report.last_attempt_at ? ` · last attempt ${utcWhen(report.last_attempt_at)}` : ""}
        </span>
        <LiveStatus {...live} />
      </div>

      {error ? (
        <Alert tone="danger" role="alert">
          {error}
        </Alert>
      ) : null}
      {notice ? (
        <Alert tone="info" role="status">
          {notice}
        </Alert>
      ) : null}

      <CollapsiblePanel title="What Ask can use" storageKey="fetch-report.ask">
        <Figures
          items={[
            {
              label: "Full text",
              value: n(report.ask.full_text),
              note: `${share(report.ask.full_text, report.total)} of ${n(report.total)} papers`,
            },
            {
              label: "Abstract only",
              value: n(report.ask.abstract_only),
              note: share(report.ask.abstract_only, report.total),
            },
            {
              label: "Nothing",
              value: n(report.ask.nothing),
              note: "no full text and no abstract",
            },
            {
              label: "Planned",
              value: n(report.ask.in_progress),
              note: "being fetched, or waiting to be marked",
            },
          ]}
        />
      </CollapsiblePanel>

      {needsPress > 0 ? (
        <CollapsiblePanel
          title="Worth a press of Fetch included papers"
          storageKey="fetch-report.press"
        >
          <div className="space-y-3 text-sm">
            <ul className="list-disc space-y-1 pl-5 text-ink">
              {report.planned.stale > 0 ? (
                <li>
                  {n(report.planned.stale)} papers finished fetching but still read
                  &quot;planned&quot;; each is asked again and marked for what it has.
                </li>
              ) : null}
              {report.planned.no_task > 0 ? (
                <li>{n(report.planned.no_task)} planned papers have no fetch task yet.</li>
              ) : null}
              {report.europe_pmc.waiting > 0 ? (
                <li>
                  {n(report.europe_pmc.waiting)} papers without a usable full text have not been
                  asked of Europe PMC by the current fetcher, which finds a paper by its DOI or
                  PMID and fetches its open full text.
                </li>
              ) : null}
            </ul>
            <div className="flex flex-wrap items-center gap-3">
              <Button variant="primary" size="sm" disabled={queuing} onClick={() => void fetchNow()}>
                {queuing ? "Queuing…" : "Fetch included papers"}
              </Button>
              <span className="max-w-xl text-xs text-muted">
                The same button as on Collections. Thousands of papers go back in the queue, and
                each site is still asked at its own pace, so it takes hours; this page follows
                along.
              </span>
            </div>
          </div>
        </CollapsiblePanel>
      ) : null}

      {report.statuses.length === 0 ? (
        <CollapsiblePanel title="Statuses" storageKey="fetch-report.statuses">
          <Empty>No paper is planned for fetching yet: include papers, then fetch them.</Empty>
        </CollapsiblePanel>
      ) : (
        report.statuses.map((status) => (
          <StatusPanel key={status.status} status={status} report={report} />
        ))
      )}

      <CollapsiblePanel
        title="Publishers of papers still without a full text"
        storageKey="fetch-report.publishers"
      >
        <div className="space-y-2">
          <p className="text-xs text-muted">
            By DOI prefix, for papers that are abstract only, waiting for an upload or archived.
            The publishers at the top are where uploads, or another licensed source, would help
            most.
          </p>
          <Publishers rows={report.publishers} />
        </div>
      </CollapsiblePanel>
    </div>
  );
}
