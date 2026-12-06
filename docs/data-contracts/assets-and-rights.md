Status: active
Owner: data steward + admin
Last verified: 2026-12-04
Source of truth: `packages/python/lab_assistant/policy/rights.py`, `application/acquisition.py`

# Assets and rights

## Assets

An asset is bytes plus what is known about them: `sha256` digest, byte size, media
type detected **from magic bytes** rather than an extension or a server's
`Content-Type`, acquisition route, source URL, licence evidence, scan verdict, and
rights verdict.

Storage key: `sha256/<ab>/<cd>/<digest>`. Identical bytes acquired by two routes are
one object with two attempt records. The digest is verified on read, so a corrupted or
substituted object is detected rather than parsed.

**Bytes deduplicate; acquisitions do not.** An asset row is unique per
`(workspace, digest, work, manifestation)`. The same PDF legitimately backs two works —
a dataset paper and its erratum — and each acquisition keeps its own attempt, rights
decision, and audit row while sharing one stored object. Deduplicating on the digest
alone attached the second acquisition to the first work and discarded its rights
decision, which made citations into it point at the wrong paper.

Re-running the *same* acquisition for the same work and manifestation is still a
no-op: that is idempotency, and it is per acquisition rather than per byte string.

## Rights are a decision, not a string

A licence label like `cc-by` does not answer "may we send this to an external model".
`RightsPolicy` evaluates ordered rules against licence, source, publisher, and route,
and returns a verdict per action:

| Action group | Actions |
|---|---|
| metadata | `discover_metadata`, `store_metadata`, `view_metadata`, `export_metadata` |
| content | `store_content`, `process_local`, `view_content`, `display_excerpt`, `display_full_content`, `export_content`, `replicate_content` |
| model transfer | `send_to_external_model`, `create_embeddings_local`, `create_embeddings_external` |
| serving | `index`, `query` |

Permission to *store* content is not permission to *display* it, and neither is
permission to *send it to a model*. Collapsing those three is how a metadata-only
licence ends up in a provider's request body.

Nor is permission to store content here permission to store it on another machine.
`replicate_content` is what lets a payload, its rendition, its search chunks and their
vectors travel to the shared archive and the readers that import it
([ADR-0026](../architecture/adr/0026-content-replication.md)). It is denied by default and
granted to open licences only when the steward sets `LAB_RIGHTS_REPLICATE_OPEN_CONTENT`.
Without it a snapshot carries the paper's records and none of its text.

Every verdict carries its evidence: which rule matched, which licence statement, which
policy version, and when it expires. **`unknown` is not `permitted`.** An unknown
verdict blocks content actions and asks a human.

## Licensed copies are archived

A copy that came under a subscription or licence is kept and not used
([ADR-0031](../architecture/adr/0031-licensed-copies-archived.md)). The policy's first
rule, `licensed-archive-only`, matches an access basis containing the word
`subscription`, `licensed`, `entitled` or `entitlement`, and denies everything that
reads the text: `process_local`, embeddings, `index`, displays, `send_to_external_model`,
exports and `replicate_content`. A deny is final, so an attested upload or an open
licence does not give them back. The asset is marked `archive_only`, its plan is
`archived`, and it is never parsed, so nothing of it is in Ask.

| Where it comes from | Access basis | Kept? |
|---|---|---|
| an upload under the library's subscription | `institutional_subscription_copy` (the form's default) | archived |
| the licensed route: a publisher's API serving this network | `elsevier_article_api_subscription` | archived, only with `LAB_RIGHTS_ARCHIVE_LICENSED_CONTENT=true` |
| an open-access upload, or an author's copy | `open_access_copy`, `author_shared_copy` | used, as its licence and attestation allow |

## Rights after publication

A release is immutable and a decision is not: `revoke_rights` rewrites the decision row,
and a snapshot already imported elsewhere cannot hear about it. Current standing therefore
travels separately, as signed policy checkpoints
([ADR-0025](../architecture/adr/0025-policy-checkpoints.md)). A reader applies the
**intersection** of the decision a snapshot froze and the checkpoint's standing, so a
checkpoint can withdraw a permission and never add one; a decision it does not mention is
withheld. Lifting an embargo or renewing a review date is a widening, and reaches readers
with the next snapshot.

## The acquisition ladder

Attempted in order, each attempt recorded with its own outcome:

1. an open-access full-text API (JATS or XML where available);
2. a publisher-declared open-access PDF;
3. a repository or preprint copy, where the manifestation is acceptable;
4. an entitled route the workspace is licensed for (`licensed_tdm`: a copy kept is
   archived, never read; only with the steward's setting);
5. **assisted upload** — a human supplies a copy they are entitled to.

Route 5 is a first-class path, not a failure. The item sits in `awaiting_user`, holding
no lease and counting toward no failure metric.

Route 1 (`open_access_api`, Europe PMC) is asked for **every** paper, whatever licence
discovery recorded: Europe PMC is asked by the paper's PMCID, or finds it by DOI or
PMID, and what it serves comes with the licence Europe PMC records, on which the copy
is decided when it arrives. A PMC or Europe PMC link names its PMCID, which is read from
it. Routes 2 and 3 (`open_repository`) are planned only when the recorded licence allows
keeping a copy; there an `http://` link is asked over https, and a landing page's
`citation_pdf_url` meta tag is followed once, with every check a link gets. Each source is
asked once per fetch, on the first route that asks it.

A file already stored for the plan (an upload, an import) marks the plan `acquired`
(`archived` for a licensed copy) without fetching again. A stored file that is not the
paper does not stop the routes: they are tried for the right copy, and the paper goes
to a person if none has it. An archived paper is asked of Europe PMC once more: an open
copy found there is read, and the archived one is kept.

There is no route that scrapes a page `robots.txt` disallows or bypasses a paywall.
`robots_blocked` and `licence_not_permitted` are permanent outcomes and never retry.
Every link a fetch follows, and every redirect hop, is checked against its site's
`robots.txt` before it is requested (`adapters/connectors/robots.py`). Rules are
RFC 9309's, longest match first. A site that refuses to show its file (401, 403, 451)
is read as disallowing everything; one that is down or rate limited is asked again
later, never taken to permit.

## Is it the paper?

A fetched or uploaded file is attached to its work only once its identity is confirmed
(`identity_evidence`, rule `identifier-or-title/2`, recorded on the asset). An
unconfirmed file is kept but never parsed, and its fetch is `identity_mismatch`.

The **front** of a PDF is its metadata (information dictionary and XMP) and its first
two pages: where a file says which work it is. Past them, DOIs are mostly references.

| The front… | Outcome |
|---|---|
| is a notice ("Correction to:", "Erratum to", "Retraction Note to") naming a DOI of its own | refused, unless the work asked for is itself that notice |
| names the work's DOI, PMID or PMCID (a DOI cut at a line break or set with a typographic hyphen still counts) | confirmed: `identifier` |
| names another work's DOI, and the work's title is in the file | confirmed: `title`; a preprint server's DOI marks it `preprint`, any other is kept as `identity_conflict` for review |
| names another work's DOI, without the title | refused: the file is another paper that cites this one |
| names no DOI | the identifier anywhere in the first three pages, else the title |

Funder DOIs (`10.13039/…`) and journal DOIs (`…/(ISSN)…`) name no work and are not
read as one. Measured on the 1,225 open-access files pacq fetched for the lab, the rule
changed no file from confirmed to refused, confirmed two the previous rule could not,
and kept a second DOI on six files that are the same article under two DOIs.

## Scanning

Every acquired or uploaded asset is scanned before it is parsed. Malware quarantines
the asset permanently: no parse, no retry, an audit row, and a steward notification.
The stub scanner is used only when scanning is explicitly disabled, and `server` mode
refuses to start with it enabled.

## Size limits

An asset over the configured limit is `too_large` — permanent, with the actual size
recorded. A worker that OOMs on a 900 MB supplementary file takes its whole queue down
with it.
