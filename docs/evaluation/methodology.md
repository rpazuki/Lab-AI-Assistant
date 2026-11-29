Status: active
Owner: technical owner + data steward
Last verified: 2026-11-29
Source of truth: `packages/python/lab_assistant/evaluation/`

# Evaluation methodology

Evaluation measures releases so the steward approving one decides with the numbers in
front of them. It never blocks publishing, at any stage ([release gates](release-gates.md)).

## Four suites

**Retrieval.** Labelled question → relevant span sets. Reports recall@k, MRR, nDCG.
`k` is how many passages Ask gives the model (`retrieval_final_top_k`, 8 by default);
a threshold may name any other depth (`recall@5`, `ndcg@3`) and the run measures it
there. A threshold naming something the run does not measure fails, with the reason:
it used to be skipped, which read as a pass. `GET /evaluation/metrics` lists what each
kind measures on the installation; the Evaluation guide explains each one.
Measured against **spans**, not works: retrieving the right paper and the wrong
paragraph is a failure the answer will inherit.

**Grounding and citation.** For each generated answer: is every claim supported by a
cited span, does every citation handle resolve, does every quote verify under the
current normalisation version. Reports citation precision, unsupported-handle rate, and
abstention correctness.

**Extraction.** Proposals against reviewer decisions. Reports per-target precision and
recall, unit-error rate, and — separately — **abstention correctness**, because
"not reported" claimed when the value is on page 4 is a different and worse error than
a wrong number.

**Policy.** Probe questions from subjects who must not see certain material. A leak is
a **hard fail** at any threshold. There is no score at which a cross-workspace
disclosure is acceptable.

## Benchmarks

`benchmarks/synthetic/` ships with the repository: retrieval smoke, policy probes, and
generation-citation cases. They are synthetic, offline, and licence-clean, so CI runs
them on every commit with no credentials.

Real lab benchmarks live outside the repository. `benchmarks/manifests/` holds their
manifests — id, digest, licence, owner — so a run names exactly which version it used
without committing material the lab may not redistribute.

## Determinism

Retrieval, fusion, and policy evaluation are deterministic and run with a fixed seed.
Generation is not; generation metrics are reported with the model revision, sampling
settings, and repeat count. A single generation sample is an anecdote.

## Running

```bash
python tools/cli/run_benchmarks.py --suite retrieval
```

Omit `--suite` to run all three. The runner seeds a two-workspace deployment in
process, publishes a release, and exits non-zero if any gate fails, so it is usable as
a CI step rather than a report someone reads. Synthetic cases name works by seed key
rather than uuid — see [`benchmarks/README.md`](../../benchmarks/README.md).

A run produces a report object: suite, benchmark id and digest, release id, embedding
profile, retrieval parameters, per-metric values, and per-case detail. Reports are
stored and referenced by digest from the release manifest, so "which evaluation gated
this release" always has an answer.

## Evaluating a release on an installation

The synthetic runner above proves wiring. To measure the corpus an installation
actually serves, register a benchmark with it and run it against a release, from the
**Evaluation** page or the API under `/api/v1/evaluation/`. Source:
`evaluation/service.py`.

Writing a benchmark and running one are separate grants. **`write_benchmarks`**
(reviewers, data stewards, admins) writes, registers and deletes unused benchmark
versions; **`run_evaluation`** (data stewards and admins) runs them, reads runs and
reads Ask feedback. A reviewer can therefore write the questions and the papers that
answer them without running anything.

- **Register.** The page's form writes a benchmark, or takes a JSON file. A registered `id@version` is
  immutable: the same version with different content is refused, so a corrected gold
  label is a new version and every run's checksum names what it measured against.
  Only `retrieval`, `generation` and `policy` benchmarks can run against a release.
- **Name papers as people know them.** A case's `relevant` list may hold `doi:…`,
  `pmid:…`, `pmcid:…` or a work id. The form finds papers by title words or by an
  identifier (`GET /evaluation/papers`) and stores each by its strongest identifier,
  so nobody needs to know a work id. Each is resolved to the work this installation
  holds. One that resolves to nothing stays in the case as a miss and is listed as
  `unresolved_relevant`: a gold paper the corpus lacks is a recall failure, not a
  case to skip.
- **Run.** A run is queued on the `evaluation` stage and completed by the compute
  worker, because a generation run asks the model once per case. It executes as the
  member who requested it, with their grants, and records who that was. A release can
  be measured once it is approved and its projection is indexed.
- **Restricted benchmarks never reach the model.** A `restricted` benchmark runs
  retrieval and policy suites only; a generation run is refused.
- **Policy probes name real accounts.** `user_email` and `workspace_slug` are resolved
  on the installation; a probe whose subject does not exist fails, because it would
  otherwise prove nothing.

What a generation run's two scores mean:

- **`citation_validity`** is the share of the handles an answer cited that were among
  the handles it was given. An invented handle lowers it in proportion; the
  `generation:no_unsupported_citations` gate fails on any.
- **`faithfulness_proxy`** is the share of the numbers in the answer that appear in
  the evidence the answer *cited*. A figure stated without a citation is checked
  against nothing and counts as unsupported. Handle digits are not numbers. Each case
  lists its `unsupported_numbers`, so a failure points at the figure. It is a cheap
  mechanical check, not a judge of meaning: a sentence with no numbers scores 1.0.

A run's verdict never gates publishing. Indexing happens after approval, so a run of a
new release exists between approval and publish: read it there, beside a run of the
release being served, and decide.

## Ask feedback

Members rate Ask answers **useful** or **not useful**. Rating shares that question and
answer with evaluators; the Ask page says so beside the buttons. `GET
/evaluation/feedback` (`run_evaluation`) lists rated answers newest first, optionally
only those rated not useful, each with the question it answered, the answer, the
release, and the papers it cited, judged with the reader's own access. Who rated it is
not returned, and each read is written to the audit log as a `member_chat_read` with
reason `evaluation_feedback`.

On the Evaluation page, **Make it a question** turns a rated answer into a benchmark
case: a new benchmark, or the next version of an existing retrieval benchmark, with
the question filled in and the cited papers proposed as relevant. A not-useful answer
may have cited the wrong papers, so the writer checks them before registering.

Feedback stays on the installation it was given on. A mirror runs no evaluation, so
its members' ratings are not read there yet.

## Interpretation

A metric moving without an accompanying change to the corpus, the profile, or the
retrieval parameters means the benchmark drifted — not that the system improved. Cases
are versioned for exactly this reason.

Next: [release gates](release-gates.md): what blocks publishing, and why evaluation does not.

## Comparing runs, cancelling, and human review

**Compare** two finished runs of the same benchmark (`GET /evaluation/compare`): every
metric with its change, every gate, and the cases whose measurements moved. Runs of
different benchmarks are refused, because their cases are different questions.

**Cancel** a queued or running run. Its task is cancelled; a worker already measuring
it finds the run cancelled when it finishes and drops the measurement.

**Human review** grades answers the automatic metrics cannot judge. From a finished
generation run, an evaluator samples cases (a stable order per run, so asking again
adds the next cases) and shares them among members with the reviewer role. Each grades
on the predecessor's form: correctness (required), completeness, citation support,
grounding and usefulness from 1 to 5; flags for hallucination, citation issue, corpus
gap, retrieval issue and generation issue; their confidence; a comment and a suggested
answer. The run shows how many answers are graded, the mean of each score and the
count of each flag. Grades sit beside the measured metrics and never change them; the
question and answer each reviewer reads are stored in the run's per-case results.
