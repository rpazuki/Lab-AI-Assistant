import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { EvaluationClient } from "@/components/EvaluationClient";
import { ApiError } from "@/lib/api";
import type { Benchmark, EvaluationRun } from "@/types";

vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/api")>();
  return {
    ...actual,
    listBenchmarks: vi.fn(),
    listReleases: vi.fn(),
    listAllReleases: vi.fn(),
    listEvaluationRuns: vi.fn(),
    registerBenchmark: vi.fn(),
    requestEvaluationRun: vi.fn(),
    getEvaluationRun: vi.fn(),
    getBenchmark: vi.fn(),
    cancelEvaluationRun: vi.fn(),
    compareEvaluationRuns: vi.fn(),
    listEvaluationReviewers: vi.fn(async () => [
      { user_id: "u7", email: "reviewer@lab.invalid", full_name: "Rev Iewer", role: "reviewer" },
    ]),
    listRunReviews: vi.fn(async () => ({
      run_id: "run-g",
      assigned: 2,
      submitted: 1,
      mean_scores: { correctness: 4, completeness: null },
      flag_counts: { corpus_gap: 1, hallucination: 0 },
      items: [],
    })),
    assignEvaluationReviews: vi.fn(async () => ({ items: [{ id: "a1" }] })),
    getMe: vi.fn(async () => ({
      user_id: "u1",
      email: "steward@lab.invalid",
      full_name: null,
      workspace: { id: "w1", slug: "rlalab", name: "RLA Lab" },
      role: "data_steward",
      capabilities: ["run_evaluation", "write_benchmarks"],
    })),
    listEvaluationFeedback: vi.fn(async () => ({ items: [], next_cursor: null })),
    findEvaluationPapers: vi.fn(async ({ refs }: { refs?: string[] }) => ({
      items: (refs ?? []).map((ref) => ({ ref, work_id: null, found: false })),
    })),
  };
});

const api = await import("@/lib/api");

/** A one-page answer from a paged endpoint. */
const page = <T,>(items: T[]) => ({ items, next_cursor: null, total: items.length });

const BENCHMARK: Benchmark = {
  benchmark_id: "rla-retrieval",
  version: "1.0.0",
  key: "rla-retrieval@1.0.0",
  kind: "retrieval",
  description: "Lab questions",
  sensitivity: "internal",
  blinded: false,
  checksum: "abcdef0123456789",
  cases: 12,
  probes: 0,
  thresholds: { "recall@5": 0.6 },
  registered_by: "u1",
  created_at: "2026-11-19T10:00:00Z",
};

function run(overrides: Partial<EvaluationRun> = {}): EvaluationRun {
  return {
    id: "run-1",
    benchmark: "rla-retrieval@1.0.0",
    benchmark_checksum: "abcdef0123456789",
    release_id: "rel-2",
    kind: "retrieval",
    status: "succeeded",
    passed: false,
    metrics: { "recall@5": 0.41667, mrr: 0.5, cases: 12 },
    gates: { "retrieval:recall@5": false },
    failures: ["recall@5 measured 0.4167 below threshold 0.6000"],
    task_id: "t1",
    requested_by: "u1",
    error_detail: null,
    created_at: "2026-11-19T10:05:00Z",
    completed_at: "2026-11-19T10:06:00Z",
    ...overrides,
  };
}

const RELEASES = {
  items: [
    { id: "rel-1", name: "corpus", semantic_version: "1.0.0", status: "superseded" },
    { id: "rel-2", name: "corpus", semantic_version: "1.1.0", status: "published" },
  ],
  aliases: [{ alias: "current", release_id: "rel-2", previous_release_id: "rel-1" }],
};

describe("EvaluationClient", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(api.listBenchmarks).mockResolvedValue([BENCHMARK]);
    vi.mocked(api.listReleases).mockResolvedValue(RELEASES as never);
    vi.mocked(api.listAllReleases).mockResolvedValue(RELEASES.items as never);
    vi.mocked(api.listEvaluationRuns).mockResolvedValue(page([run()]));
  });

  it("shows each run's verdict, metrics and the release it measured", async () => {
    render(<EvaluationClient />);
    expect(await screen.findByText("failed gates")).toBeInTheDocument();
    expect(screen.getByText("on corpus@1.1.0")).toBeInTheDocument();
    expect(screen.getByText("0.417")).toBeInTheDocument();
  });

  it("queues the chosen benchmark against the served release by default", async () => {
    vi.mocked(api.requestEvaluationRun).mockResolvedValue(run({ status: "queued" }));
    render(<EvaluationClient />);
    await screen.findByText("failed gates");
    await userEvent.click(screen.getByRole("button", { name: "Run" }));
    await waitFor(() =>
      expect(api.requestEvaluationRun).toHaveBeenCalledWith({
        benchmark_id: "rla-retrieval",
        version: "1.0.0",
        release_id: "rel-2",
      }),
    );
    expect(await screen.findByRole("status")).toHaveTextContent("queued against corpus@1.1.0");
  });

  it("opens a run's gates, failures and per-case results", async () => {
    vi.mocked(api.getEvaluationRun).mockResolvedValue(
      run({ per_case: [{ case_id: "q1", recall_at_k: 0, unresolved_relevant: ["pmid:1"] }] }),
    );
    render(<EvaluationClient />);
    await userEvent.click(await screen.findByRole("button", { name: "Details" }));
    expect(await screen.findByText("retrieval:recall@5=fail")).toBeInTheDocument();
    expect(screen.getByText("pmid:1")).toBeInTheDocument();
    expect(screen.getByText(/below threshold/)).toBeInTheDocument();
  });

  it("lists what is wrong with a rejected benchmark file", async () => {
    vi.mocked(api.registerBenchmark).mockRejectedValue(
      new ApiError({
        type: "about:blank",
        title: "schema violation",
        status: 422,
        detail: "the benchmark file is not valid",
        error_class: "schema_violation",
        context: { problems: ["version: Field required"] },
      }),
    );
    render(<EvaluationClient />);
    await userEvent.click(await screen.findByRole("button", { name: "Load a file" }));
    await userEvent.click(screen.getByRole("button", { name: "Start from an example" }));
    await userEvent.click(screen.getByRole("button", { name: "Register" }));
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("the benchmark file is not valid");
    expect(alert).toHaveTextContent("version: Field required");
  });

  it("asks again while a run is still on the queue", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      vi.mocked(api.listEvaluationRuns).mockResolvedValue(page([run({ status: "queued", metrics: {} })]));
      render(<EvaluationClient />);
      await screen.findByText("queued");
      const before = vi.mocked(api.listEvaluationRuns).mock.calls.length;
      await vi.advanceTimersByTimeAsync(4100);
      expect(vi.mocked(api.listEvaluationRuns).mock.calls.length).toBeGreaterThan(before);
    } finally {
      vi.useRealTimers();
    }
  });

  it("cancels a queued run", async () => {
    vi.mocked(api.listEvaluationRuns).mockResolvedValue(page([run({ status: "queued", metrics: {} })]));
    vi.mocked(api.cancelEvaluationRun).mockResolvedValue(run({ status: "cancelled" }));
    render(<EvaluationClient />);
    await userEvent.click(await screen.findByRole("button", { name: "Cancel" }));
    expect(api.cancelEvaluationRun).toHaveBeenCalledWith("run-1");
  });

  it("compares two finished runs", async () => {
    vi.mocked(api.listEvaluationRuns).mockResolvedValue(page([
      run(),
      run({ id: "run-2", release_id: "rel-1" }),
    ]));
    vi.mocked(api.compareEvaluationRuns).mockResolvedValue({
      base: { id: "run-1", benchmark: "rla-retrieval@1.0.0", release_id: "rel-2" },
      candidate: { id: "run-2", benchmark: "rla-retrieval@1.0.0", release_id: "rel-1" },
      same_version: true,
      metrics: [{ name: "recall@5", base: 0.5, candidate: 0.75, delta: 0.25 }],
      gates: [{ name: "retrieval:recall@5", base: false, candidate: true }],
      changed_cases: [{ case_id: "q1", only_in: null, changes: { hits: { base: 0, candidate: 1 } } }],
      unchanged_cases: 3,
    });
    render(<EvaluationClient />);
    const compare = await screen.findByRole("button", { name: "Compare selected (0/2)" });
    expect(compare).toBeDisabled();
    // The button shows once access is known; the runs arrive after it.
    await userEvent.click(
      await screen.findByRole("checkbox", { name: "Compare rla-retrieval@1.0.0 on corpus@1.1.0" }),
    );
    await userEvent.click(
      await screen.findByRole("checkbox", { name: "Compare rla-retrieval@1.0.0 on corpus@1.0.0" }),
    );
    await userEvent.click(screen.getByRole("button", { name: "Compare selected (2/2)" }));

    expect(api.compareEvaluationRuns).toHaveBeenCalledWith("run-1", "run-2");
    expect(await screen.findByText("+0.250")).toBeInTheDocument();
    expect(screen.getByText("1 case changed, 3 unchanged")).toBeInTheDocument();
    expect(screen.getByText("hits: 0 → 1")).toBeInTheDocument();
  });

  it("assigns a generation run's answers for human review", async () => {
    const generation = run({ id: "run-g", kind: "generation", passed: true, gates: { g: true }, failures: [] });
    vi.mocked(api.listEvaluationRuns).mockResolvedValue(page([generation]));
    vi.mocked(api.getEvaluationRun).mockResolvedValue(generation);
    render(<EvaluationClient />);
    await userEvent.click(await screen.findByRole("button", { name: "Details" }));
    const section = await screen.findByRole("region", { name: "Human review" });
    expect(section).toHaveTextContent("1 of 2 answers graded.");
    expect(section).toHaveTextContent("corpus gap ×1");

    await userEvent.click(screen.getByRole("checkbox", { name: "Rev Iewer" }));
    await userEvent.clear(screen.getByRole("spinbutton", { name: "Answers to sample" }));
    await userEvent.type(screen.getByRole("spinbutton", { name: "Answers to sample" }), "5");
    await userEvent.click(screen.getByRole("button", { name: "Assign answers" }));
    expect(api.assignEvaluationReviews).toHaveBeenCalledWith("run-g", {
      reviewer_ids: ["u7"],
      sample_size: 5,
    });
    expect(await screen.findByText("1 answer assigned.")).toBeInTheDocument();
  });

  it("opens a registered benchmark in the editor and registers the next version", async () => {
    vi.mocked(api.getBenchmark).mockResolvedValue({
      ...BENCHMARK,
      definition: {
        benchmark_id: "rla-retrieval",
        version: "1.0.0",
        kind: "retrieval",
        description: "Lab questions",
        origin: "lab",
        licence: "internal",
        permitted_use: "testing",
        cases: [{ case_id: "q1", question: "Which strain?", relevant: ["doi:10.1/a"] }],
        thresholds: { "recall@5": 0.6 },
      },
    });
    vi.mocked(api.registerBenchmark).mockResolvedValue({ ...BENCHMARK, version: "1.0.1", key: "rla-retrieval@1.0.1", created: true });
    render(<EvaluationClient />);
    await userEvent.click(await screen.findByRole("button", { name: "Edit as new version" }));
    expect(api.getBenchmark).toHaveBeenCalledWith("rla-retrieval", "1.0.0");
    await userEvent.click(await screen.findByRole("button", { name: "Register rla-retrieval@1.0.1" }));
    expect(api.registerBenchmark).toHaveBeenCalledWith(expect.objectContaining({ version: "1.0.1" }));
    expect(await screen.findByRole("status")).toHaveTextContent("Registered rla-retrieval@1.0.1.");
  });

  it("lets a benchmark writer write without the run controls", async () => {
    vi.mocked(api.getMe).mockResolvedValueOnce({
      user_id: "u2",
      email: "reviewer@lab.invalid",
      full_name: null,
      workspace: { id: "w1", slug: "rlalab", name: "RLA Lab" },
      role: "reviewer",
      capabilities: ["write_benchmarks"],
    });
    render(<EvaluationClient />);
    expect(await screen.findByRole("button", { name: "Write one" })).toBeInTheDocument();
    expect(screen.queryByText("Run an evaluation")).not.toBeInTheDocument();
    expect(screen.queryByText("Feedback from Ask")).not.toBeInTheDocument();
    expect(api.listEvaluationRuns).not.toHaveBeenCalled();
    expect(api.listEvaluationFeedback).not.toHaveBeenCalled();
  });

  it("turns an answer rated not useful into a benchmark question", async () => {
    vi.mocked(api.listEvaluationFeedback).mockResolvedValue({
      items: [
        {
          id: "f1",
          message_id: "m1",
          rating: 1,
          useful: false,
          comment: "missed the glycerol papers",
          created_at: "2026-11-28T10:00:00Z",
          question: "Which strains made lipids from glycerol?",
          answer: "Only YL-A [E0123456789].",
          release_label: "rla-corpus 1.1.0",
          cited: [
            { handle: "E0123456789", ref: "doi:10.1/a", title: "Yarrowia on glycerol", year: 2024, journal: null, withheld: false },
          ],
        },
      ],
      next_cursor: null,
    });
    render(<EvaluationClient />);
    expect(await screen.findByText("Which strains made lipids from glycerol?")).toBeInTheDocument();
    expect(screen.getByText("“missed the glycerol papers”")).toBeInTheDocument();
    expect(api.listEvaluationFeedback).toHaveBeenCalledWith({ notUseful: true, after: null, limit: 20 });

    await userEvent.click(screen.getByRole("button", { name: "Make it a question" }));
    const question = await screen.findByRole("textbox", { name: "Question" });
    expect(question).toHaveValue("Which strains made lipids from glycerol?");
    expect(screen.getByText("New benchmark")).toBeInTheDocument();
    // The cited paper is proposed as relevant, to be checked.
    const relevant = screen.getByRole("group", { name: "Relevant papers for q1" });
    expect(await within(relevant).findByText("doi:10.1/a")).toBeInTheDocument();
  });
});
