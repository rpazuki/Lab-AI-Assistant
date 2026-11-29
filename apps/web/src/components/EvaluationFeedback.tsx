"use client";

/**
 * What members said about Ask answers, where benchmarks are written.
 *
 * Rating an answer on Ask shares that question and answer with evaluators; this
 * is where they read it. An answer marked not useful is the best source of a
 * benchmark question there is: someone needed it answered and the corpus, or the
 * answer, fell short. **Make it a question** opens the benchmark form with the
 * question filled in and the papers the answer cited proposed as relevant, to be
 * corrected, since a not-useful answer may well have cited the wrong ones.
 *
 * Who rated an answer is not shown, and every read is recorded by the API.
 */

import { useCallback, useEffect, useState } from "react";

import { Markdown } from "@/components/ask/Markdown";
import { Alert, Button, Empty, Panel, StateChip, row, rowList } from "@/components/ui/primitives";
import { listEvaluationFeedback } from "@/lib/api";
import type { Benchmark, EvaluationFeedback } from "@/types";

/** A question taken from feedback, on its way into a benchmark. */
export interface CaseFromFeedback {
  question: string;
  relevant: string[];
  notes: string;
  /** "new", or the key of the benchmark version to extend: "rla-retrieval@1.0.0". */
  target: string;
}

const PAGE = 20;

const selectClass =
  "rounded-control border border-border-strong bg-surface px-2 py-1 text-xs text-ink";

function FeedbackItem({
  item,
  benchmarks,
  canWrite,
  onMakeCase,
}: {
  item: EvaluationFeedback;
  benchmarks: Benchmark[];
  canWrite: boolean;
  onMakeCase: (draft: CaseFromFeedback) => void;
}) {
  const [open, setOpen] = useState(false);
  const [target, setTarget] = useState("new");
  const retrieval = benchmarks.filter((benchmark) => benchmark.kind === "retrieval");

  return (
    <li className={`${row} space-y-2`}>
      <div className="flex flex-wrap items-center gap-2">
        <StateChip state={item.useful ? "useful" : "not_useful"} kind="flag" />
        <span className="text-xs text-muted">
          {[
            item.created_at ? new Date(item.created_at).toLocaleString() : null,
            item.release_label ? `release ${item.release_label}` : null,
          ]
            .filter(Boolean)
            .join(" · ")}
        </span>
      </div>
      <p className="font-semibold text-heading">{item.question ?? "(question not found)"}</p>
      {item.comment && item.comment !== "not useful" ? (
        <p className="border-l-2 border-warning-strong/40 pl-2 text-sm text-ink">
          “{item.comment}”
        </p>
      ) : null}
      {item.cited.length > 0 ? (
        <div className="text-xs">
          <p className="text-muted">It cited:</p>
          <ul className="list-disc pl-5 text-ink">
            {item.cited.map((paper) => (
              <li key={paper.handle}>
                {paper.title ?? "Untitled"}
                {paper.year ? ` (${paper.year})` : ""}
                {paper.ref ? <span className="font-mono text-muted"> {paper.ref}</span> : null}
                {paper.withheld ? <span className="text-warning-strong"> — no longer served</span> : null}
              </li>
            ))}
          </ul>
        </div>
      ) : (
        <p className="text-xs text-muted">It cited no paper.</p>
      )}
      <div className="flex flex-wrap items-center gap-2">
        <Button variant="ghost" size="sm" aria-expanded={open} onClick={() => setOpen((v) => !v)}>
          {open ? "Hide the answer" : "Read the answer"}
        </Button>
        {canWrite && item.question ? (
          <>
            <label className="flex items-center gap-1 text-xs text-muted">
              <span>Add to</span>
              <select
                aria-label={`Benchmark for "${item.question}"`}
                className={selectClass}
                value={target}
                onChange={(event) => setTarget(event.target.value)}
              >
                <option value="new">a new benchmark</option>
                {retrieval.map((benchmark) => (
                  <option key={benchmark.key} value={benchmark.key}>
                    {benchmark.key} (as its next version)
                  </option>
                ))}
              </select>
            </label>
            <Button
              size="sm"
              onClick={() =>
                onMakeCase({
                  question: item.question ?? "",
                  relevant: item.cited
                    .filter((paper) => paper.ref && !paper.withheld)
                    .map((paper) => paper.ref!),
                  notes: item.useful
                    ? "From an Ask answer rated useful."
                    : `From an Ask answer rated not useful${
                        item.comment && item.comment !== "not useful" ? `: ${item.comment}` : ""
                      }. Check the relevant papers: the answer may have cited the wrong ones.`,
                  target,
                })
              }
            >
              Make it a question
            </Button>
          </>
        ) : null}
      </div>
      {open && item.answer ? (
        <div className="rounded-control border border-border bg-surface-subtle p-3">
          <Markdown text={item.answer} />
        </div>
      ) : null}
    </li>
  );
}

export function EvaluationFeedbackPanel({
  benchmarks,
  canWrite,
  onMakeCase,
}: {
  benchmarks: Benchmark[];
  canWrite: boolean;
  onMakeCase: (draft: CaseFromFeedback) => void;
}) {
  const [notUseful, setNotUseful] = useState(true);
  const [items, setItems] = useState<EvaluationFeedback[]>([]);
  const [cursor, setCursor] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);

  const load = useCallback(
    async (after: string | null) => {
      setLoading(true);
      try {
        const page = await listEvaluationFeedback({ notUseful, after, limit: PAGE });
        setItems((current) => (after ? [...current, ...page.items] : page.items));
        setCursor(page.next_cursor);
        setError(null);
      } catch (caught) {
        setError(caught instanceof Error ? caught.message : "feedback could not be loaded");
      } finally {
        setLoading(false);
      }
    },
    [notUseful],
  );

  useEffect(() => {
    void load(null);
  }, [load]);

  return (
    <Panel
      title="Feedback from Ask"
      flush
      aside={
        <label className="flex items-center gap-2 text-xs text-ink">
          <input
            type="checkbox"
            checked={notUseful}
            onChange={(event) => setNotUseful(event.target.checked)}
          />
          Not useful only
        </label>
      }
    >
      <p className="border-b border-border px-5 py-2 text-xs text-muted">
        Answers members rated on Ask. Rating shares the question and answer with evaluators;
        who rated it is not shown, and each time this list is read it is recorded in the audit
        log.
      </p>
      {error ? (
        <div className="px-5 py-3">
          <Alert tone="danger" role="alert">
            {error}
          </Alert>
        </div>
      ) : null}
      {items.length === 0 && !loading ? (
        <div className="px-5 py-3">
          <Empty>
            {notUseful ? "No answer has been rated not useful." : "No answer has been rated yet."}
          </Empty>
        </div>
      ) : (
        <ul className={`${rowList} text-sm`} aria-label="Rated answers">
          {items.map((item) => (
            <FeedbackItem
              key={item.id}
              item={item}
              benchmarks={benchmarks}
              canWrite={canWrite}
              onMakeCase={onMakeCase}
            />
          ))}
        </ul>
      )}
      {cursor ? (
        <div className="border-t border-border px-5 py-2">
          <Button variant="ghost" size="sm" disabled={loading} onClick={() => void load(cursor)}>
            {loading ? "Loading…" : "Show older"}
          </Button>
        </div>
      ) : null}
    </Panel>
  );
}
