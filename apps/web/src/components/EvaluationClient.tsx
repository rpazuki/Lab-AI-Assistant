"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { DeleteButton } from "@/components/ui/DeleteButton";
import { LiveStatus } from "@/components/ui/LiveStatus";
import { Pager } from "@/components/ui/Pager";
import { SortHeader, TableSearch } from "@/components/ui/table";
import { Alert, Button, Empty, Field, Panel, StateChip, row, rowList } from "@/components/ui/primitives";
import {
  BenchmarkEditor,
  EMPTY_BENCHMARK,
  type BenchmarkDefinition,
} from "@/components/BenchmarkEditor";
import { type CaseFromFeedback, EvaluationFeedbackPanel } from "@/components/EvaluationFeedback";
import { AnswerReviewSection, RunComparisonPanel } from "@/components/EvaluationWorkbench";
import {
  ApiError,
  cancelEvaluationRun,
  deleteBenchmark,
  deleteEvaluationRun,
  getBenchmark,
  getEvaluationRun,
  getMe,
  listBenchmarks,
  listEvaluationRuns,
  listAllReleases,
  listReleases,
  registerBenchmark,
  requestEvaluationRun,
} from "@/lib/api";
import { BENCHMARK_FIELDS } from "@/lib/evaluationTerms";
import { useLiveRefresh } from "@/lib/useLiveRefresh";
import { usePager } from "@/lib/usePager";
import { useTable } from "@/lib/useTable";
import type { Benchmark, EvaluationRun, Page, Release } from "@/types";

/** A starting point for a benchmark file: a retrieval set naming papers by DOI. */
export const EXAMPLE_BENCHMARK = {
  benchmark_id: "rla-retrieval",
  version: "1.0.0",
  kind: "retrieval",
  description: "Questions lab members ask, with the papers that answer them.",
  origin: "written by the lab",
  licence: "internal",
  permitted_use: "internal evaluation",
  sensitivity: "internal",
  cases: [
    {
      case_id: "yarrowia-lipid-titre",
      question: "Which Yarrowia lipolytica strains reached the highest lipid titre?",
      relevant: ["doi:10.1000/example-one", "pmid:12345678"],
    },
  ],
  thresholds: { "recall@5": 0.6, citation_ready_rate: 0.8 },
};

const select =
  "w-full rounded-control border border-border-strong bg-surface px-3 py-2 text-sm text-ink shadow-control focus:border-primary";

/**
 * Evaluation: write benchmarks, run one against a release, read the result, and
 * read what members said about Ask answers.
 *
 * Writing a benchmark and running one are separate grants: a reviewer may write
 * the questions and the papers that answer them without running anything, so the
 * run controls, the runs and the feedback show only to those who run evaluations.
 * Which releases can be measured, which benchmarks are valid, and whether a run
 * passed are the API's decisions; this page shows them and polls while a run is
 * on the worker queue. A refusal arrives as the API's own explanation. A run's
 * result informs whoever approves a release; it never blocks publishing.
 */
export function EvaluationClient() {
  const [capabilities, setCapabilities] = useState<Set<string> | null>(null);
  const canRun = capabilities?.has("run_evaluation") ?? false;
  const canWrite = capabilities?.has("write_benchmarks") ?? false;
  const [incoming, setIncoming] = useState<CaseFromFeedback | null>(null);
  useEffect(() => {
    getMe()
      .then((me) => setCapabilities(new Set(me.capabilities)))
      .catch(() => setCapabilities(new Set()));
  }, []);
  const [benchmarks, setBenchmarks] = useState<Benchmark[]>([]);
  const [releases, setReleases] = useState<Release[]>([]);
  const [runPage, setRunPage] = useState<Page<EvaluationRun>>({ items: [], next_cursor: null, total: 0 });
  const runs = runPage.items;
  const runPager = usePager(20);
  const [error, setError] = useState<{ message: string; problems: string[] } | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const [benchmarkKey, setBenchmarkKey] = useState("");
  const [releaseId, setReleaseId] = useState("");
  const [busy, setBusy] = useState(false);
  const [compare, setCompare] = useState<string[]>([]);
  const [comparing, setComparing] = useState<[string, string] | null>(null);

  const fail = useCallback((caught: unknown, fallback: string) => {
    const problems =
      caught instanceof ApiError && Array.isArray(caught.context.problems)
        ? (caught.context.problems as unknown[]).map(String)
        : [];
    setError({ message: caught instanceof Error ? caught.message : fallback, problems });
  }, []);

  const refresh = useCallback(async () => {
    try {
      // Every release, for the menu and the labels; the runs a page at a time.
      if (capabilities === null) return;
      const empty: Page<EvaluationRun> = { items: [], next_cursor: null, total: 0 };
      // A benchmark writer who does not run evaluations reads benchmarks only.
      const [benchmarkItems, releaseBody, everyRelease, runItems] = await Promise.all([
        listBenchmarks(),
        canRun ? listReleases({ limit: 1 }) : Promise.resolve({ aliases: [] as { alias: string; release_id: string | null }[] }),
        canRun ? listAllReleases() : Promise.resolve([] as Release[]),
        canRun
          ? listEvaluationRuns({ after: runPager.cursor, limit: runPager.pageSize })
          : Promise.resolve(empty),
      ]);
      setBenchmarks(benchmarkItems);
      setReleases(everyRelease);
      setRunPage(runItems);
      // Default to what is being served: the release most people will ask about.
      const served = releaseBody.aliases.find((alias) => alias.alias === "current")?.release_id;
      setReleaseId((current) => current || served || everyRelease[0]?.id || "");
      setBenchmarkKey((current) => current || benchmarkItems[0]?.key || "");
    } catch (caught) {
      fail(caught, "evaluation could not be loaded");
    }
  }, [fail, runPager.cursor, runPager.pageSize, capabilities, canRun]);

  const live = useLiveRefresh(refresh, {
    active: runs.some((run) => run.status === "queued" || run.status === "running"),
  });
  const reload = live.refresh;
  // Another page of runs loads at once rather than at the next scheduled refresh.
  useEffect(() => {
    void reload();
  }, [refresh, reload]);

  const releaseLabel = useMemo(() => {
    const labels = new Map(
      releases.map((release) => [release.id, `${release.name}@${release.semantic_version}`]),
    );
    return (id: string | null) => (id ? (labels.get(id) ?? id.slice(0, 8)) : "—");
  }, [releases]);

  async function act(action: () => Promise<unknown>, done: string, fallback: string) {
    setNotice(null);
    try {
      await action();
      live.kick();
      await live.refresh();
      setError(null);
      setNotice(done);
    } catch (caught) {
      fail(caught, fallback);
    }
  }

  function toggleCompare(runId: string) {
    setCompare((current) =>
      current.includes(runId)
        ? current.filter((id) => id !== runId)
        : [...current, runId].slice(-2),
    );
  }

  // Runs seen on any page, so two runs from different pages can still be compared.
  const [seen, setSeen] = useState<Record<string, EvaluationRun>>({});
  useEffect(() => {
    setSeen((current) => ({ ...current, ...Object.fromEntries(runs.map((run) => [run.id, run])) }));
  }, [runs]);

  const describeRun = (runId: string) => {
    const run = seen[runId];
    return run ? `${run.benchmark} on ${releaseLabel(run.release_id)}` : runId.slice(0, 8);
  };

  async function startRun() {
    const benchmark = benchmarks.find((item) => item.key === benchmarkKey);
    if (!benchmark || !releaseId) return;
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      await requestEvaluationRun({
        benchmark_id: benchmark.benchmark_id,
        version: benchmark.version,
        release_id: releaseId,
      });
      setNotice(`${benchmark.key} is queued against ${releaseLabel(releaseId)}.`);
      live.kick();
      await live.refresh();
    } catch (caught) {
      fail(caught, "the run could not be queued");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="space-y-4">
      {error ? (
        <div role="alert" className="space-y-1">
          <Alert tone="danger">{error.message}</Alert>
          {error.problems.length > 0 ? (
            <ul className="list-disc pl-6 font-mono text-xs text-danger-strong">
              {error.problems.map((problem) => (
                <li key={problem}>{problem}</li>
              ))}
            </ul>
          ) : null}
        </div>
      ) : null}
      {notice ? (
        <Alert tone="info" role="status">
          {notice}
        </Alert>
      ) : null}

      {canRun ? (
        <>
      <Panel title="Run an evaluation">
        {benchmarks.length === 0 ? (
          <Empty>Register a benchmark below first.</Empty>
        ) : (
          <div className="grid gap-4 sm:grid-cols-[1fr_1fr_auto] sm:items-end">
            <Field label="Benchmark" info={BENCHMARK_FIELDS["Benchmark"]}>
              <select
                className={select}
                value={benchmarkKey}
                onChange={(event) => setBenchmarkKey(event.target.value)}
              >
                {benchmarks.map((benchmark) => (
                  <option key={benchmark.key} value={benchmark.key}>
                    {benchmark.key} ({benchmark.kind})
                  </option>
                ))}
              </select>
            </Field>
            <Field label="Release" info={BENCHMARK_FIELDS["Release"]}>
              <select
                className={select}
                value={releaseId}
                onChange={(event) => setReleaseId(event.target.value)}
              >
                {releases.length === 0 ? <option value="">No releases yet</option> : null}
                {releases.map((release) => (
                  <option key={release.id} value={release.id}>
                    {release.name}@{release.semantic_version} ({release.status})
                  </option>
                ))}
              </select>
            </Field>
            <Button onClick={startRun} disabled={busy || !benchmarkKey || !releaseId}>
              {busy ? "Queuing…" : "Run"}
            </Button>
          </div>
        )}
        <p className="mt-3 text-xs text-muted">
          A release can be measured once it is approved and indexed. Runs execute on the
          evaluation worker as you, with your access; a generation run asks the model one
          question per case.
        </p>
      </Panel>

      <Panel
        title="Runs"
        flush
        aside={
          <span className="flex flex-wrap items-center gap-3">
            <LiveStatus {...live} />
            <Button
              variant="ghost"
              size="sm"
              disabled={compare.length !== 2}
              onClick={() => setComparing([compare[0]!, compare[1]!])}
            >
              Compare selected ({compare.length}/2)
            </Button>
          </span>
        }
      >
        {runs.length === 0 ? (
          <div className="px-5 py-3">
            <Empty>No evaluation has run yet.</Empty>
          </div>
        ) : (
          <ul className={`${rowList} text-sm`}>
            {runs.map((run) => (
              <RunRow
                key={run.id}
                run={run}
                releaseLabel={releaseLabel(run.release_id)}
                selected={compare.includes(run.id)}
                onSelect={() => toggleCompare(run.id)}
                onCancel={() =>
                  act(
                    () => cancelEvaluationRun(run.id),
                    `${run.benchmark} is cancelled.`,
                    "the run could not be cancelled",
                  )
                }
                onDelete={() =>
                  act(
                    () => deleteEvaluationRun(run.id),
                    `The ${run.status} run of ${run.benchmark} is deleted.`,
                    "the run could not be deleted",
                  )
                }
              />
            ))}
          </ul>
        )}
        <Pager
          pager={runPager}
          shown={runs.length}
          total={runPage.total}
          nextCursor={runPage.next_cursor}
          label="evaluation runs"
        />
      </Panel>

      {comparing ? (
        <RunComparisonPanel
          baseId={comparing[0]}
          candidateId={comparing[1]}
          describe={describeRun}
          onClose={() => setComparing(null)}
        />
      ) : null}

        </>
      ) : null}

      <BenchmarksPanel
        canWrite={canWrite}
        incoming={incoming}
        onIncomingTaken={() => setIncoming(null)}
        benchmarks={benchmarks}
        // From the server: the runs list is paged, so the page cannot tell.
        usedKeys={new Set(benchmarks.filter((b) => (b.runs ?? 0) > 0).map((b) => b.key))}
        onDelete={(benchmark) =>
          act(
            () => deleteBenchmark(benchmark.benchmark_id, benchmark.version),
            `${benchmark.key} is deleted.`,
            "the benchmark could not be deleted",
          )
        }
        onRegistered={async (message) => {
          setError(null);
          setNotice(message);
          await live.refresh();
        }}
        onError={(caught) => fail(caught, "the benchmark could not be registered")}
      />

      {canRun ? (
        <EvaluationFeedbackPanel
          benchmarks={benchmarks}
          canWrite={canWrite}
          onMakeCase={(draft) => {
            setNotice(null);
            setIncoming(draft);
          }}
        />
      ) : null}
    </div>
  );
}

function verdict(run: EvaluationRun): string {
  if (run.status !== "succeeded") return run.status;
  return run.passed ? "passed" : "failed gates";
}

function formatMetric(value: unknown): string {
  return typeof value === "number" && !Number.isInteger(value) ? value.toFixed(3) : String(value);
}

function RunRow({
  run,
  releaseLabel,
  selected,
  onSelect,
  onCancel,
  onDelete,
}: {
  run: EvaluationRun;
  releaseLabel: string;
  selected: boolean;
  onSelect: () => void;
  onCancel: () => void;
  onDelete: () => void;
}) {
  const [detail, setDetail] = useState<EvaluationRun | null>(null);
  const [open, setOpen] = useState(false);

  async function toggle() {
    const next = !open;
    setOpen(next);
    if (next) setDetail(await getEvaluationRun(run.id).catch(() => null));
  }

  return (
    <li className={row}>
      <div className="flex flex-wrap items-center gap-2">
        {run.status === "succeeded" ? (
          <input
            type="checkbox"
            aria-label={`Compare ${run.benchmark} on ${releaseLabel}`}
            checked={selected}
            onChange={onSelect}
          />
        ) : null}
        <strong className="text-heading">{run.benchmark}</strong>
        <span className="text-muted">on {releaseLabel}</span>
        <StateChip state={verdict(run)} kind="evaluation_run" />
        <span className="ml-auto text-xs text-muted">
          {run.created_at ? new Date(run.created_at).toLocaleString() : ""}
        </span>
        {run.status === "queued" || run.status === "running" ? (
          <Button variant="danger" size="sm" onClick={onCancel}>
            Cancel
          </Button>
        ) : null}
        {run.status === "failed" || run.status === "cancelled" ? (
          <DeleteButton
            what={`this ${run.status} run of ${run.benchmark}`}
            consequence="It has no result; it is refused if its answers were assigned for review."
            onDelete={onDelete}
          />
        ) : null}
        <Button variant="ghost" size="sm" onClick={toggle} aria-expanded={open}>
          {open ? "Hide" : "Details"}
        </Button>
      </div>
      {Object.keys(run.metrics).length > 0 ? (
        <dl className="mt-2 flex flex-wrap gap-x-5 gap-y-1 font-mono text-xs">
          {Object.entries(run.metrics).map(([name, value]) => (
            <div key={name} className="flex gap-1.5">
              <dt className="text-muted">{name}</dt>
              <dd className="text-ink">{formatMetric(value)}</dd>
            </div>
          ))}
        </dl>
      ) : null}
      {run.error_detail ? (
        <Alert tone="danger" className="mt-2 break-all font-mono text-xs">
          {run.error_detail}
        </Alert>
      ) : null}
      {open ? <RunDetail run={detail ?? run} /> : null}
      {open && run.kind === "generation" && run.status === "succeeded" ? (
        <div className="mt-3">
          <AnswerReviewSection runId={run.id} />
        </div>
      ) : null}
    </li>
  );
}

function RunDetail({ run }: { run: EvaluationRun }) {
  const cases = run.per_case ?? [];
  // Question and answer text are long; reviewers read them on the review page.
  const hidden = new Set(["retrieved", "question", "answer"]);
  const columns = Array.from(
    new Set(cases.flatMap((item) => Object.keys(item)).filter((key) => !hidden.has(key))),
  );
  const cell = (value: unknown) =>
    Array.isArray(value) ? value.join(", ") : value === undefined ? "" : formatMetric(value);
  const table = useTable(cases, {
    columns: Object.fromEntries(
      columns.map((column) => [
        column,
        (item: (typeof cases)[number]) => {
          const value = item[column];
          return typeof value === "number" || typeof value === "boolean" ? value : cell(value);
        },
      ]),
    ),
    searchText: (item) => columns.map((column) => cell(item[column])).join(" "),
  });
  return (
    <div className="mt-3 space-y-3">
      {Object.keys(run.gates).length > 0 ? (
        <ul className="flex flex-wrap gap-1">
          {Object.entries(run.gates).map(([gate, ok]) => (
            <li key={gate}>
              <StateChip state={`${gate}=${ok ? "pass" : "fail"}`} />
            </li>
          ))}
        </ul>
      ) : null}
      {run.failures.length > 0 ? (
        <ul className="list-disc pl-6 text-xs text-danger-strong">
          {run.failures.map((failure) => (
            <li key={failure}>{failure}</li>
          ))}
        </ul>
      ) : null}
      {cases.length > 0 ? (
        <div className="overflow-x-auto rounded-control border border-border">
          <TableSearch table={table} label="cases" placeholder="Filter cases" />
          <table className="data-table font-mono text-xs">
            <thead>
              <tr>
                {columns.map((column) => (
                  <SortHeader key={column} table={table} column={column}>
                    {column}
                  </SortHeader>
                ))}
              </tr>
            </thead>
            <tbody>
              {table.rows.map((item, index) => (
                <tr key={index}>
                  {columns.map((column) => (
                    <td key={column} className="align-top text-ink">
                      {cell(item[column])}
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : null}
      <p className="font-mono text-xs text-muted">
        benchmark checksum {run.benchmark_checksum.slice(0, 16)}
        {run.task_id ? ` · task ${run.task_id}` : ""}
      </p>
    </div>
  );
}

function BenchmarksPanel({
  canWrite,
  incoming,
  onIncomingTaken,
  benchmarks,
  usedKeys,
  onDelete,
  onRegistered,
  onError,
}: {
  /** May write and register benchmarks; without it the list is read-only. */
  canWrite: boolean;
  /** A question taken from Ask feedback, to open in the form. */
  incoming: CaseFromFeedback | null;
  onIncomingTaken: () => void;
  benchmarks: Benchmark[];
  /** Benchmark versions some listed run measured against: those are kept. */
  usedKeys: Set<string>;
  onDelete: (benchmark: Benchmark) => void;
  onRegistered: (message: string) => Promise<void>;
  onError: (caught: unknown) => void;
}) {
  const [adding, setAdding] = useState(false);
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const [editor, setEditor] = useState<{ initial: BenchmarkDefinition; editing: boolean } | null>(
    null,
  );

  const editorRef = useRef<HTMLDivElement>(null);

  // A question from feedback opens the form: a new benchmark, or the next version
  // of the one chosen, with the question added at the end.
  useEffect(() => {
    if (!incoming) return;
    onIncomingTaken();
    const fresh = {
      question: incoming.question,
      relevant: incoming.relevant,
      notes: incoming.notes,
    };
    void (async () => {
      try {
        if (incoming.target === "new") {
          setEditor({
            initial: { ...EMPTY_BENCHMARK, cases: [{ case_id: "q1", ...fresh }] },
            editing: false,
          });
        } else {
          const chosen = benchmarks.find((benchmark) => benchmark.key === incoming.target);
          if (!chosen) return;
          const full = await getBenchmark(chosen.benchmark_id, chosen.version);
          const definition = full.definition as BenchmarkDefinition;
          const cases = definition.cases ?? [];
          const taken = new Set(cases.map((item) => item.case_id));
          let n = cases.length + 1;
          while (taken.has(`feedback-${n}`)) n += 1;
          setEditor({
            initial: { ...definition, cases: [...cases, { case_id: `feedback-${n}`, ...fresh }] },
            editing: true,
          });
        }
        setAdding(false);
        window.setTimeout(() => editorRef.current?.scrollIntoView?.({ behavior: "smooth" }), 0);
      } catch (caught) {
        onError(caught);
      }
    })();
  }, [incoming, onIncomingTaken, benchmarks, onError]);

  async function openEditor(benchmark: Benchmark) {
    try {
      const full = await getBenchmark(benchmark.benchmark_id, benchmark.version);
      setEditor({ initial: full.definition as BenchmarkDefinition, editing: true });
      setAdding(false);
    } catch (caught) {
      onError(caught);
    }
  }

  async function saveEdited(definition: BenchmarkDefinition) {
    try {
      const saved = await registerBenchmark(definition);
      setEditor(null);
      await onRegistered(
        saved.created
          ? `Registered ${saved.key}.`
          : `${saved.key} was already registered with this content; nothing changed.`,
      );
    } catch (caught) {
      onError(caught);
    }
  }

  async function readFile(file: File | undefined) {
    if (file) setText(await file.text());
  }

  async function register() {
    let definition: unknown;
    try {
      definition = JSON.parse(text);
    } catch {
      onError(new Error("The benchmark is not valid JSON."));
      return;
    }
    setBusy(true);
    try {
      const saved = await registerBenchmark(definition);
      setText("");
      setAdding(false);
      await onRegistered(
        saved.created
          ? `Registered ${saved.key}.`
          : `${saved.key} was already registered with this content; nothing changed.`,
      );
    } catch (caught) {
      onError(caught);
    } finally {
      setBusy(false);
    }
  }

  return (
    <Panel
      title="Benchmarks"
      flush
      aside={
        canWrite ? (
          <div className="flex gap-2">
            <Button
              variant="ghost"
              size="sm"
              onClick={() => {
                setAdding(false);
                setEditor({ initial: EMPTY_BENCHMARK, editing: false });
              }}
            >
              Write one
            </Button>
            <Button variant="ghost" size="sm" onClick={() => setAdding((value) => !value)}>
              {adding ? "Cancel" : "Load a file"}
            </Button>
          </div>
        ) : null
      }
    >
      {editor ? (
        <div ref={editorRef} className="border-b border-border p-5">
          <BenchmarkEditor
            initial={editor.initial}
            editing={editor.editing}
            onSave={saveEdited}
            onCancel={() => setEditor(null)}
          />
        </div>
      ) : null}
      {adding ? (
        <div className="space-y-3 border-b border-border p-5">
          <Field label="Benchmark file (JSON)">
            <input
              type="file"
              accept="application/json,.json"
              onChange={(event) => void readFile(event.target.files?.[0])}
              className="block text-sm text-ink file:mr-3 file:rounded-control file:border file:border-border-strong file:bg-surface file:px-2.5 file:py-1 file:text-xs"
            />
          </Field>
          <Field label="Or paste it">
            <textarea
              value={text}
              onChange={(event) => setText(event.target.value)}
              rows={10}
              spellCheck={false}
              className="w-full rounded-control border border-border-strong bg-surface px-3 py-2 font-mono text-xs text-ink shadow-control focus:border-primary"
            />
          </Field>
          <div className="flex flex-wrap items-center gap-2">
            <Button onClick={register} disabled={busy || !text.trim()}>
              {busy ? "Registering…" : "Register"}
            </Button>
            <Button
              variant="ghost"
              onClick={() => setText(JSON.stringify(EXAMPLE_BENCHMARK, null, 2))}
            >
              Start from an example
            </Button>
          </div>
          <p className="text-xs text-muted">
            <code>kind</code> is <code>retrieval</code>, <code>generation</code> or{" "}
            <code>policy</code>. Name relevant papers as <code>doi:…</code>,{" "}
            <code>pmid:…</code>, <code>pmcid:…</code> or a work id; one the corpus does not hold
            counts as a miss. A registered version cannot change: register a correction as a
            new <code>version</code>. Questions in a <code>restricted</code> benchmark are
            never sent to the model, so it runs retrieval and policy only.
          </p>
        </div>
      ) : null}
      {benchmarks.length === 0 ? (
        <div className="px-5 py-3">
          <Empty>No benchmark is registered.</Empty>
        </div>
      ) : (
        <ul className={`${rowList} text-sm`}>
          {benchmarks.map((benchmark) => (
            <li key={benchmark.key} className={row}>
              <div className="flex flex-wrap items-center gap-2">
                <strong className="text-heading">{benchmark.key}</strong>
                <StateChip state={benchmark.kind} kind="benchmark_kind" />
                <StateChip state={benchmark.sensitivity} kind="benchmark_sensitivity" />
                {benchmark.blinded ? <StateChip state="blinded" kind="flag" /> : null}
                <span className="ml-auto font-mono text-xs text-muted">
                  {benchmark.cases + benchmark.probes} {benchmark.kind === "policy" ? "probes" : "cases"}
                  {" · "}
                  {benchmark.checksum.slice(0, 12)}
                </span>
                {canWrite ? (
                  <Button variant="ghost" size="sm" onClick={() => openEditor(benchmark)}>
                    Edit as new version
                  </Button>
                ) : null}
                {canWrite && !usedKeys.has(benchmark.key) ? (
                  <DeleteButton
                    what={`benchmark ${benchmark.key}`}
                    consequence="No run has measured against this version."
                    onDelete={() => onDelete(benchmark)}
                  />
                ) : null}
              </div>
              {benchmark.description ? (
                <p className="mt-1 text-muted">{benchmark.description}</p>
              ) : null}
              {Object.keys(benchmark.thresholds).length > 0 ? (
                <p className="mt-1 font-mono text-xs text-ink">
                  thresholds:{" "}
                  {Object.entries(benchmark.thresholds)
                    .map(([name, value]) => `${name} ≥ ${value}`)
                    .join(", ")}
                </p>
              ) : null}
            </li>
          ))}
        </ul>
      )}
    </Panel>
  );
}
