"use client";

/**
 * The two plain links that take papers away as a spreadsheet: one CSV, or a zip
 * of CSVs of at most {@link QUEUE_ROWS_PER_FILE} rows each, so the fetching left
 * to do by hand can be shared out or done a batch at a time.
 *
 * A link, not a button: the browser downloads it with the session cookie, so
 * nothing is assembled in this page's memory and tens of thousands of rows do
 * not depend on the tab staying open.
 *
 * Which papers is said in one of two ways, and one export answers both. `filters`
 * is a search of the queue: what Collections downloads, and what a status panel
 * on the fetch report and each of its "why" rows are. `group` names a figure on
 * that report instead — what Ask can use, what a press of Fetch would move, one
 * publisher's papers — for the numbers that cut across statuses and so are no
 * search anyone could write.
 *
 * The links are written once here so the two never drift: a reader who learns
 * what "A zip of CSVs, 100 papers each" means learns it for the whole app.
 */

import {
  QUEUE_ROWS_PER_FILE,
  acquisitionQueueDownloadUrl,
  fetchReportDownloadUrl,
} from "@/lib/api";
import type { PlanFilters } from "@/types";

/** The papers to take away: a search of the queue, or a figure on the report. */
type Papers = { filters: PlanFilters; group?: never } | { group: string; filters?: never };

export function QueueDownload({
  label,
  filters,
  group,
  name,
  className = "text-xs text-muted",
}: {
  /** What the links take away, read before them: "Download these 40 papers:". */
  label?: string;
  /** The group's accessible name; it must say which rows these links take. */
  name: string;
  /** Size and tone, which the label inherits; the links keep their own colour. */
  className?: string;
} & Papers) {
  const href = (format: "csv" | "zip") =>
    group === undefined
      ? acquisitionQueueDownloadUrl(format, filters)
      : fetchReportDownloadUrl(format, group);
  return (
    <div
      className={`flex flex-wrap items-center gap-x-4 gap-y-1 ${className}`}
      role="group"
      aria-label={name}
    >
      {label ? <span>{label}</span> : null}
      <a className="text-link underline hover:no-underline" href={href("csv")} download>
        One CSV
      </a>
      <a className="text-link underline hover:no-underline" href={href("zip")} download>
        A zip of CSVs, {QUEUE_ROWS_PER_FILE} papers each
      </a>
    </div>
  );
}
