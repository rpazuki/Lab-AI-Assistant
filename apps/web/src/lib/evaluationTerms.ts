/**
 * What each benchmark field and each evaluation metric means, said once.
 *
 * The benchmark form shows these beside its fields (the info button), and the
 * Evaluation guide lists them, so the two cannot drift apart.
 */

/** Explanations of the benchmark form's fields, by their label. */
export const BENCHMARK_FIELDS = {
  "Benchmark id":
    "A short, stable name such as rla-lipid-retrieval. Every version of the benchmark shares it, and it cannot change once registered.",
  Version:
    "A registered version never changes. To correct a question or its papers, register the next version (1.0.0 becomes 1.0.1). Each run records the version it measured.",
  Kind:
    "retrieval: does search find the papers that answer each question? generation: are the release's answers grounded in what they cite? policy: does access control hold for named accounts?",
  Sensitivity:
    "internal: a generation run may send the questions to the model. restricted: they never leave this installation, so generation runs are refused; retrieval and policy runs work as usual.",
  Description: "What the set measures, for whoever chooses a benchmark to run.",
  Question:
    "Written as a lab member would ask it. A retrieval run searches with it; a generation run asks it of the release.",
  "Case id":
    "Names the question across versions, so two runs can be compared question by question. Unique within the benchmark; keep it when you reword the question.",
  "Papers that answer it":
    "The gold set: every paper a good search should find for this question. Recall counts how many of them come back. A paper the collection does not hold still counts, as a miss.",
  "Notes (optional)":
    "For people only: where the question came from, or why these papers. Runs ignore it.",
  Thresholds:
    "What a run must reach to pass: a metric and a value from 0 to 1. A run passes a threshold when the metric is at least the value. Passing informs whoever approves a release; it never blocks publishing.",
  Benchmark: "The question set to run. Only retrieval, generation and policy benchmarks can run against a release.",
  Release:
    "The release to measure: any approved one whose search index is built. The release served now is chosen first.",
} as const;

export type BenchmarkField = keyof typeof BENCHMARK_FIELDS;

/** A metric as the guide names it, with its meaning. */
export interface MetricTerm {
  term: string;
  meaning: string;
}

const RECALL =
  "Of the papers that answer a question, the share found among the papers of the first n passages, averaged over all questions. From 0 to 1: 0.6 means 60% of the gold papers were found. n is part of the name: recall@8 looks at the first 8 passages, recall@5 at the first 5. A threshold may name any n, and the run measures it there.";
const NDCG =
  "Like recall@n, but it rewards finding the gold papers near the top: a gold paper in first place counts for more than one in eighth place. From 0 to 1; 1 when every gold paper comes before any other.";

export const METRIC_TERMS: MetricTerm[] = [
  { term: "recall@n (retrieval)", meaning: RECALL },
  { term: "ndcg@n (retrieval)", meaning: NDCG },
  {
    term: "mrr (retrieval)",
    meaning:
      "Mean reciprocal rank: 1 divided by the position of the first gold paper, averaged over all questions. 1 means the first passage came from a gold paper every time; 0.5, the second on average; 0, none was found.",
  },
  {
    term: "citation_ready_rate (retrieval)",
    meaning:
      "The share of retrieved passages a reader can open as evidence: a verified quotation or a parsed paragraph. From 0 to 1; below 1 means some passages could not be opened.",
  },
  {
    term: "citation_validity (generation)",
    meaning:
      "The share of the citations in each answer that point at passages the answer was given, averaged. 1 means no answer invented a citation.",
  },
  {
    term: "faithfulness_proxy (generation)",
    meaning:
      "The share of the numbers in each answer that appear in the passages it cited, averaged. A mechanical check, not a judge of meaning: an answer with no numbers scores 1.",
  },
  {
    term: "A threshold's value",
    meaning:
      "A number from 0 to 1, written as a decimal: 0.6, not 60%. Each metric above is a share or a score in that range.",
  },
];

/** What one metric name means, or null for a name no run reports. */
export function metricMeaning(name: string): string | null {
  const trimmed = name.trim();
  const depth = /^(recall|ndcg)@(\d{1,3})$/.exec(trimmed);
  if (depth) {
    const n = depth[2] ?? "n";
    const first = (depth[1] === "recall" ? RECALL : NDCG).split(". From")[0] ?? "";
    return `${first.replace(/\bn\b/g, n)}. From 0 to 1.`;
  }
  const found = METRIC_TERMS.find((item) => item.term.startsWith(`${trimmed} `));
  return found ? found.meaning : null;
}
