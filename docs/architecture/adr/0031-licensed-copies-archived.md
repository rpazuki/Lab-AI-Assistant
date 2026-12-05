Status: proposed
Owner: technical owner + data steward
Last verified: 2026-12-04
Applies to: keeping licensed (subscription) copies of papers, and keeping them out of Ask

# ADR-0031: A licensed copy is archived, and nothing reads it

Proposed rather than accepted: whether the fetcher may keep subscription copies at
all is the data steward's decision (`LAB_RIGHTS_ARCHIVE_LICENSED_CONTENT`), and how
licensed text may later be searched is a decision this one leaves open.

## Context

The lab is entitled to more papers than are open: on the university network,
Elsevier's article API serves subscribed articles too (ADR-0030). The lab wants
those copies held by the system that holds everything else, rather than in a
folder on someone's machine.

But it cannot yet put them into Ask. Ask searches locally and has a model write
the answer from the passages it found, and that model may be an external one. Until
the two can be told apart, with licensed passages kept to a local model or to
search alone, any licensed text that enters the search index can reach an external
model. Elsevier's text-mining licence also limits what may be shown of subscribed
content (200 characters of quotation), and nothing here enforces that limit yet.

A person's upload was already the way in for licensed copies, under an attestation,
and it was decided like an open paper: parsed, indexed and searchable.

## Decision

**A copy that came under a subscription or licence is archived: stored, retained,
and never read.** The first rule of the default rights policy,
`licensed-archive-only`, matches an access basis naming a subscription or licence
(the words `subscription`, `licensed`, `entitled`, `entitlement`; the upload form's
default, `institutional_subscription_copy`, is one) and denies every action that
reads the text: `process_local`, the embeddings, `index`, both displays,
`send_to_external_model`, the exports and `replicate_content`. A deny is final, so no
later rule (an attested upload's, an open licence's) gives them back. What is left is
`store_content` and `retain`.

- **It is never parsed.** The parse gate already refuses an asset whose decision does
  not permit `process_local`; the fetcher and both upload paths also do not ask for a
  parse. With no parse there is no rendition, no chunk, no vector, no release item: the
  copy is not in Ask in any form, and so it cannot reach a model.
- **It is visible as archived.** The asset is marked `archive_only`; its plan is
  `archived` (a new acquisition state), and a bulk import reports the file as
  `archived`. The Progress page counts them.
- **Its abstract may still stand in for it.** An archived copy is never read, so the
  abstract fallback treats the paper as one without full text; its plan stays
  `archived`.

**The fetcher keeps licensed copies only by the steward's setting.** With
`LAB_RIGHTS_ARCHIVE_LICENSED_CONTENT=true` the policy gains `licensed-tdm-archive`,
allowing `store_content` and `retain` on the `licensed_tdm` route. Planning then adds
that route to a paper's ladder, after the open routes and before a person's upload,
when a registered source serves it (`serves_licensed`; today Elsevier's article API,
with its key). **Fetch included papers** gives the route to every waiting paper whose
plan lacks it, once.

- A source may meet a subscribed copy on either route. Elsevier's connector returns it
  marked `licensed`, with access basis `elsevier_article_api_subscription`, only when
  the plan has the licensed route (`keep_licensed`); otherwise it refuses it, as
  before. The fetcher decides a licensed copy on the `licensed_tdm` route whichever
  route asked, so a paper is asked about once.
- An open article met on the licensed route is used as any open article is: its
  access basis says open, and its licence decides.
- Without the setting nothing changes: subscribed articles are refused and not kept.
  A plan given the route earlier keeps nothing once the setting is off, because the
  rights decision has the last word.

`acquisition/5`: the fetcher's version moves, so papers tried before are asked again.

## Consequences

- Licensed copies are held in the object store with their rights decisions, attempts
  and audit rows, like any asset, and go into backups with it. They never go to the
  shared archive or a reader (`replicate_content` is denied).
- **A person's upload under a subscription is archived too.** Before this, it was
  parsed and searchable. Decisions already made keep their actions: a licensed upload
  made earlier stays searchable until a steward revokes its rights
  (`RefreshService.revoke_rights`).
- An upload whose access basis names neither a subscription nor a licence (an
  author's copy, `open_access_copy`) is decided as before. The words are the switch,
  so an access basis should say what the copy is.
- Licensed papers are not answered from. A licensed paper with an abstract on record
  is answered from its abstract only while the abstract fallback is on.

## Alternatives considered

**Keep licensed copies in a separate store.** Rejected: the object store already
keys every object by digest and keeps its rights decision beside it. A second store
would be a second place to back up, restore and delete from, for no protection the
decision does not already give.

**Index licensed copies, and keep them from the model at answer time.** Rejected for
now: it is the local/external split this decision waits for, and an index entry
withheld only at answer time is one bug from a provider's request body.

**Refuse licensed uploads.** Rejected: a person entitled to a copy may keep it, and
refusing the upload sends the copy back to a personal folder.

## Revisit when

- Ask can keep licensed passages to local search or a local model: then a rule may
  allow `process_local` and `index` for licensed copies, with the excerpt limit their
  licences set, and the archived copies are parsed from what is already held;
- another publisher's API serves the lab's subscription.
