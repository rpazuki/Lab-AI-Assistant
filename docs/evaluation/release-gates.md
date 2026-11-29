Status: active
Owner: data steward
Last verified: 2026-11-29
Source of truth: `packages/python/lab_assistant/domain/release.py`, `application/releases.py`

# Release gates

**Evaluation never blocks publishing, at any stage.** No benchmark can be required
for publishing, no evaluation result is checked when a release is published, and
there is nothing to override. A run's result informs the steward who approves a
release, who decides.

What does stop a release is its own validation, described below.

## The release's own gates

**Validate** on the Releases page checks the release itself and records each gate in
its `gate_results`. Publishing refuses while any is false (`publish_blockers` in
`domain/release.py`):

| Gate | Holds when |
|---|---|
| `relational_integrity` | every item points at rows that exist |
| `evidence_span_validity` | every included evidence span verifies under the current normalisation version |
| `access_policy_completeness` | every item carries the access policy it is served under |
| `identity_conflict_absence` | no included paper is in an unresolved identity conflict |
| `required_review_status` | the claims the release includes are reviewed |
| `deterministic_manifest_hash` | the manifest hashes the same when built again |
| `non_empty` | the release contains something |

Publishing also needs an approver recorded and the search index of every embedding
profile ready. None of these has an override: each is a defect in the release, not a
number to negotiate. `publish_blockers` names every failure at once.

## Evaluation results

An evaluation run measures one release against one benchmark
([methodology](methodology.md)). Its **gates** are its own pass or fail: each metric
against the threshold the benchmark sets (`retrieval:recall@5`,
`generation:citation_validity`), plus the checks with no threshold
(`generation:no_unsupported_citations`, and `policy:zero_leakage`, which fails on any
leak). A run that "failed gates" is a finding about that release for whoever approves
it to read. It does not change what may be published.

Comparing a run on the new release with one on the release being served, on the same
benchmark, is how a steward sees whether the new release is better before approving
it. See [methodology](methodology.md).

## History

Until 2026-11-29 a steward could mark a benchmark version required for publishing,
and an admin could publish past it with a recorded reason. That was removed: the audit
log keeps the `release_gate_changed` and `release_gate_overridden` events recorded
before then, and the table that held the requirements (`release_gate_benchmarks`) is
no longer read.
