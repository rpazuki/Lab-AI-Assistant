"""Release-aware retrieval with policy before scoring.

Order of operations, and it is the whole security property:

1. resolve the release from the alias or the caller's pin;
2. compute the set of works the caller may query **before** any search runs;
3. search lexical, vector, and structured claim projections within that set;
4. fuse with reciprocal rank fusion, optionally rerank;
5. filter again after ranking, as defence in depth;
6. mint opaque citation handles — the only identifiers the generator may return.

Counts and analytics use the same filter. A user must not be able to infer the
existence of a record they cannot open, including from a total.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

from lab_assistant.application.context import ActorContext, ServiceContext
from lab_assistant.application.mirror_access import (
    read_withheld,
    served_release_id,
    withheld_work_ids,
)
from lab_assistant.application.pagination import iter_pages
from lab_assistant.application.scope_access import collection_work_ids, reachable_work_ids
from lab_assistant.contracts.canonical import sha256_text
from lab_assistant.contracts.models import EvidenceBlock
from lab_assistant.contracts.policy import PolicyAction, ResourceRef, ResourceType
from lab_assistant.domain.assets import is_abstract
from lab_assistant.domain.states import RelevanceState

__all__ = [
    "RETRIEVAL_PROFILE_VERSION",
    "RetrievalPlan",
    "RetrievalResult",
    "RetrievalService",
    "reciprocal_rank_fusion",
    "work_label",
]

RETRIEVAL_PROFILE_VERSION = "default/1"


def reciprocal_rank_fusion(
    ranked_lists: Sequence[Sequence[str]], *, k: int = 60
) -> dict[str, float]:
    """Standard RRF. Deterministic and independent of score scales."""
    scores: dict[str, float] = {}
    for ranking in ranked_lists:
        for position, key in enumerate(ranking, start=1):
            scores[key] = scores.get(key, 0.0) + 1.0 / (k + position)
    return scores


@dataclass(frozen=True, slots=True)
class RetrievalPlan:
    """What the planner decided to do, recorded on the answer."""

    classification: str
    use_lexical: bool
    use_vector: bool
    use_claims: bool
    rewritten_queries: tuple[str, ...]
    release_id: UUID
    profile_version: str = RETRIEVAL_PROFILE_VERSION


@dataclass(slots=True)
class RetrievalResult:
    plan: RetrievalPlan
    evidence: list[EvidenceBlock] = field(default_factory=list)
    #: handle -> provenance needed to store the citation and resolve it later.
    handle_index: dict[str, dict[str, Any]] = field(default_factory=dict)
    claims: list[dict[str, Any]] = field(default_factory=list)
    scores: dict[str, float] = field(default_factory=dict)
    denied_count: int = 0
    candidate_count: int = 0
    #: chunk key -> how it was found: "words" (lexical), "meaning" (vector), or both.
    found_by: dict[str, tuple[str, ...]] = field(default_factory=dict)

    @property
    def is_empty(self) -> bool:
        return not self.evidence and not self.claims


def _rights_withhold(row, now) -> bool:
    """A work whose rights were revoked, or whose permission has lapsed."""
    if {"prohibited", "expired"} & set(row.rights_states):
        return True
    due = row.earliest_review_due
    if due is None:
        return False
    if due.tzinfo is None:  # SQLite hands timestamps back naive; they were stored as UTC
        from datetime import UTC

        due = due.replace(tzinfo=UTC)
    return now >= due


#: Page size for the corpus-wide visibility scan. One page is one query; the number
#: trades round trips against how much of a page sits in memory at once.
_VISIBILITY_PAGE_SIZE = 500

_STRUCTURED_HINTS = (
    "how much",
    "what yield",
    "titre",
    "titer",
    "g/l",
    "percent",
    "temperature",
    "highest",
    "compare",
    "which strain",
)


class RetrievalService:
    def __init__(self, context: ServiceContext) -> None:
        self._context = context

    def classify(self, query: str) -> tuple[str, bool, bool, bool]:
        """Classify a query into retrieval paths.

        Transparent rules rather than a model: the classification is recorded on
        the answer, so it has to be explainable.
        """
        lowered = query.casefold()
        structured = any(hint in lowered for hint in _STRUCTURED_HINTS)
        if structured:
            return "structured_and_evidence", True, True, True
        return "evidence", True, True, False

    async def visible_work_ids(
        self,
        actor: ActorContext,
        *,
        action: PolicyAction = PolicyAction.QUERY,
        scope_id: UUID | None = None,
    ) -> tuple[list[UUID], int]:
        """Works this caller may query, computed before any scoring.

        Every work in the workspace is considered, page by page. A fixed limit here
        would be an access-control filter that silently stops being complete once a
        corpus outgrows it — and it would fail *open* for retrieval (works beyond
        the limit vanish for everyone) while looking like a performance setting.

        ``scope_id`` narrows the answer to one collection, and only to one the
        caller may reach — an unreachable collection is refused as one that is
        not there. It can never widen the answer: it is applied on top of the
        access filter, never instead of it. What it leaves out is not counted as
        withheld either, because it is the caller's own choice; a filter that
        reported its own effect as material being kept from someone would be
        read as an access problem and taken to an admin.
        """
        context = self._context
        policy_input = actor.policy_input(now=context.now())
        allowed: list[UUID] = []
        denied = 0
        async with context.uow_factory() as uow:
            # Which scopes this caller may reach, resolved once. `None` means
            # every one of them, and then no paper is filtered on this account.
            reachable = await reachable_work_ids(uow, context, actor)
            # The one collection asked for, if any. Resolved here so an
            # unreachable one is refused before any paper is read.
            chosen = (
                None
                if scope_id is None
                else await collection_work_ids(uow, context, actor, scope_id)
            )
            # Papers this mirror stopped serving, for everyone on it. Empty on
            # a publisher, which keeps no such list.
            removed = await withheld_work_ids(
                uow, actor.workspace_id, await read_withheld(uow, actor.workspace_id)
            )

            async def page(after: UUID | None, size: int):
                return await uow.works.list_work_visibility(
                    actor.workspace_id, limit=size, after_id=after
                )

            now = context.now()
            async for row in iter_pages(page, page_size=_VISIBILITY_PAGE_SIZE):
                if not row.is_active or row.relevance == RelevanceState.EXCLUDED.value:
                    continue
                if chosen is not None and row.work_id not in chosen:
                    # Outside the collection asked for. Not counted: the caller
                    # narrowed this themselves, and nothing is being kept from
                    # them. Checked first, so "withheld" keeps meaning "inside
                    # what you asked for, and still not yours".
                    continue
                if _rights_withhold(row, now):
                    # Revoked or lapsed: withheld before scoring, and counted,
                    # whoever is asking and whatever groups say.
                    denied += 1
                    continue
                if reachable is not None and row.work_id not in reachable:
                    # Found only by scopes this caller has no grant for.
                    denied += 1
                    continue
                if row.work_id in removed:
                    # Found only by scopes this mirror removed.
                    denied += 1
                    continue
                resource = ResourceRef(
                    resource_type=ResourceType.WORK,
                    resource_id=row.work_id,
                    restricted_to_groups=row.restricted_to_groups,
                    sensitivity=row.sensitivity,
                )
                if context.policy_engine.allows(policy_input, action=action, resource=resource):
                    allowed.append(row.work_id)
                else:
                    denied += 1
        return allowed, denied

    async def retrieve(
        self,
        actor: ActorContext,
        *,
        query: str,
        release_id: UUID | None = None,
        alias: str = "current",
        top_k: int | None = None,
        phrases: bool = False,
        match: str = "both",
        scope_id: UUID | None = None,
    ) -> RetrievalResult:
        """The passages that answer ``query``, best first, as this caller may see them.

        Ask and evaluation use the defaults. Search passes ``phrases`` (quoted
        phrases, or, -word, as in a search box) and may keep to one way of
        finding passages: ``match`` is ``words``, ``meaning`` or ``both``.

        ``scope_id`` keeps the answer to one collection. Leaving it out is wider
        than naming every collection: a paper no collection found — uploaded by
        hand, or left behind by a deleted discovery run — belongs to none of
        them and is still answered from.
        """
        context = self._context
        index = context.require_search_index()
        settings = context.settings

        async with context.uow_factory() as uow:
            resolved_release = await served_release_id(
                uow, actor.workspace_id, release_id=release_id, alias=alias
            )

        classification, use_lexical, use_vector, use_claims = self.classify(query)
        if match == "words":
            use_vector = False
        elif match == "meaning":
            use_lexical = False
        # Each search's pool is at least as deep as the result asked for, so a
        # search for 30 passages is not cut to the 20 each search returns for Ask.
        lexical_pool = max(settings.retrieval_lexical_top_k, top_k or 0)
        vector_pool = max(settings.retrieval_vector_top_k, top_k or 0)
        plan = RetrievalPlan(
            classification=classification,
            use_lexical=use_lexical,
            use_vector=use_vector and context.embedding_provider is not None,
            use_claims=use_claims,
            rewritten_queries=(query,),
            release_id=resolved_release,
        )

        allowed_work_ids, denied = await self.visible_work_ids(actor, scope_id=scope_id)
        if not allowed_work_ids:
            return RetrievalResult(plan=plan, denied_count=denied)

        lexical_rows: list[dict[str, Any]] = []
        vector_rows: list[dict[str, Any]] = []
        if plan.use_lexical:
            lexical_rows = await index.lexical_search(
                actor.workspace_id,
                resolved_release,
                query=query,
                top_k=lexical_pool,
                work_ids=allowed_work_ids,
                phrases=phrases,
            )
        if plan.use_vector:
            embedder = context.require_embeddings()
            vector = await embedder.embed_query(query)
            vector_rows = await index.vector_search(
                actor.workspace_id,
                resolved_release,
                profile_id=embedder.profile.profile_id,
                vector=vector,
                top_k=vector_pool,
                work_ids=allowed_work_ids,
            )

        by_key: dict[str, dict[str, Any]] = {}
        for row in [*lexical_rows, *vector_rows]:
            by_key.setdefault(row["chunk_key"], row)
        fused = reciprocal_rank_fusion(
            [
                [row["chunk_key"] for row in lexical_rows],
                [row["chunk_key"] for row in vector_rows],
            ]
        )
        ranked_keys = sorted(fused, key=lambda key: (-fused[key], key))

        # Post-ranking filter: defence in depth against a projection that
        # contains a row it should not.
        policy_input = actor.policy_input(now=context.now())
        allowed_set = set(allowed_work_ids)
        final_keys: list[str] = []
        for key in ranked_keys:
            row = by_key[key]
            work_id = UUID(str(row["work_id"]))
            if work_id not in allowed_set:
                denied += 1
                continue
            if not context.policy_engine.allows(
                policy_input,
                action=PolicyAction.QUERY,
                resource=ResourceRef(resource_type=ResourceType.WORK, resource_id=work_id),
            ):
                denied += 1
                continue
            final_keys.append(key)

        limit = top_k or settings.retrieval_final_top_k
        lexical_keys = {row["chunk_key"] for row in lexical_rows}
        vector_keys = {row["chunk_key"] for row in vector_rows}
        result = RetrievalResult(
            plan=plan,
            candidate_count=len(by_key),
            denied_count=denied,
            scores={key: round(fused[key], 6) for key in final_keys[:limit]},
            found_by={
                key: tuple(
                    name
                    for name, keys in (("words", lexical_keys), ("meaning", vector_keys))
                    if key in keys
                )
                for key in final_keys[:limit]
            },
        )

        abstract_renditions: dict[str, bool] = {}
        # Several passages often come from one paper: look it up once.
        labels: dict[UUID, dict[str, Any]] = {}
        async with context.uow_factory() as uow:
            for key in final_keys[:limit]:
                row = by_key[key]
                work_id = UUID(str(row["work_id"]))
                if work_id not in labels:
                    labels[work_id] = await self._work_label(uow, actor.workspace_id, work_id)
                work_meta = labels[work_id]
                abstract_only = await _from_abstract(
                    uow, actor.workspace_id, row.get("rendition_id"), abstract_renditions
                )
                display_restricted = not context.policy_engine.allows(
                    policy_input,
                    action=PolicyAction.DISPLAY_FULL_CONTENT,
                    resource=ResourceRef(resource_type=ResourceType.WORK, resource_id=work_id),
                )
                span_id = await self._span_for_row(uow, actor.workspace_id, row)
                handle = _mint_handle(release_id=resolved_release, chunk_key=key, span_id=span_id)
                text = row["content"]
                if display_restricted:
                    text = _bounded_excerpt(text)
                result.evidence.append(
                    EvidenceBlock(
                        handle=handle,
                        text=text,
                        work_title=work_meta.get("title"),
                        work_year=work_meta.get("year"),
                        source_label=work_meta.get("source_label"),
                        locator=_locator_label(row),
                        display_restricted=display_restricted,
                        abstract_only=abstract_only,
                        journal=work_meta.get("journal"),
                        authors=tuple(work_meta.get("authors") or ()),
                        doi=work_meta.get("doi"),
                        pmid=work_meta.get("pmid"),
                        pmcid=work_meta.get("pmcid"),
                        section=row.get("section_label"),
                        page=row.get("page"),
                        chunk_type=row.get("chunk_type"),
                    )
                )
                result.handle_index[handle] = {
                    "chunk_key": key,
                    "work_id": str(work_id),
                    "rendition_id": row.get("rendition_id"),
                    "evidence_span_id": str(span_id) if span_id else None,
                    "release_id": str(resolved_release),
                    "score": result.scores.get(key),
                    "node_ids": row.get("node_ids", []),
                    "display_label": _locator_label(row),
                    "abstract_only": abstract_only,
                }

            if plan.use_claims:
                claim_rows = await index.claim_search(
                    actor.workspace_id,
                    resolved_release,
                    top_k=limit,
                    # Policy before scoring, for structured claims exactly as for
                    # evidence chunks. The post-filter below stays as defence in
                    # depth rather than as the only filter.
                    work_ids=allowed_work_ids,
                )
                for claim_row in claim_rows:
                    work_id = UUID(str(claim_row["work_id"]))
                    if work_id not in allowed_set:
                        denied += 1
                        continue
                    result.claims.append(claim_row)
                    span_ids = claim_row.get("evidence_span_ids") or []
                    span_id = UUID(str(span_ids[0])) if span_ids else None
                    handle = _mint_handle(
                        release_id=resolved_release,
                        chunk_key=f"claim:{claim_row['revision_id']}",
                        span_id=span_id,
                    )
                    result.handle_index[handle] = {
                        "claim_revision_id": str(claim_row["revision_id"]),
                        "work_id": str(work_id),
                        "evidence_span_id": str(span_id) if span_id else None,
                        "release_id": str(resolved_release),
                        "display_label": f"{claim_row['predicate']} claim",
                    }
                    claim_row["handle"] = handle

        result.denied_count = denied
        return result

    async def open_passage(
        self,
        actor: ActorContext,
        *,
        chunk_key: str,
        release_id: UUID | None = None,
        alias: str = "current",
    ) -> dict[str, Any]:
        """A search result in its paper: the paragraph it is in, and where that is.

        The same checks as a search: the passage's release must be one this
        installation serves, and its paper one the caller may query, or it is
        "not found" rather than a disclosure that it exists. Opening it needs the
        excerpt right a cited passage needs; without the right to the full text,
        the paragraph is cut to an excerpt, as the result itself was.
        """
        from lab_assistant.application.chat import _release_label
        from lab_assistant.application.parsing import ParsingService
        from lab_assistant.application.passage_place import passage_nodes, place_of
        from lab_assistant.contracts.errors import NotFound, PolicyDenied

        context = self._context
        index = context.require_search_index()
        ws = actor.workspace_id
        async with context.uow_factory() as uow:
            resolved = await served_release_id(uow, ws, release_id=release_id, alias=alias)
            label = await _release_label(uow, ws, resolved)
        row = await index.get_chunk(ws, resolved, chunk_key)
        if row is None:
            raise NotFound("this passage is not in the release being searched")
        work_id = UUID(str(row["work_id"]))
        allowed, _ = await self.visible_work_ids(actor)
        policy_input = actor.policy_input(now=context.now())

        def allows(action: PolicyAction) -> bool:
            return context.policy_engine.allows(
                policy_input,
                action=action,
                resource=ResourceRef(resource_type=ResourceType.WORK, resource_id=work_id),
            )

        if work_id not in set(allowed) or not allows(PolicyAction.QUERY):
            raise NotFound("this passage is not in the release being searched")
        if not allows(PolicyAction.DISPLAY_EXCERPT):
            raise PolicyDenied("you may not view this evidence")
        async with context.uow_factory() as uow:
            rendition = await uow.renditions.get_rendition(ws, UUID(str(row["rendition_id"])))
        if rendition is None:
            raise NotFound("the paper this passage came from is no longer held here")
        document = await ParsingService(context).load_document(ws, rendition)
        node_ids = list(row.get("node_ids") or [])
        nodes = passage_nodes(document, node_ids)
        restricted = not allows(PolicyAction.DISPLAY_FULL_CONTENT)
        if restricted:
            nodes = [{**node, "text": _bounded_excerpt(node["text"])} for node in nodes]
        return {
            "resolved": bool(nodes),
            "reason": None if nodes else "the passage's paragraph is not in the parsed paper",
            "span": None,
            "nodes": nodes,
            "place": place_of(document, node_ids),
            "release_label": label,
            "display_restricted": restricted,
        }

    async def _work_label(self, uow, workspace_id: UUID, work_id: UUID) -> dict[str, Any]:
        return await work_label(uow, workspace_id, work_id)

    async def _span_for_row(self, uow, workspace_id: UUID, row: dict[str, Any]) -> UUID | None:
        """Find the evidence span covering a chunk's first node, if one exists.

        Retrieval citations resolve to verified spans; a chunk without one cites
        its rendition node and is flagged rather than presented as evidence.
        """
        rendition_id = row.get("rendition_id")
        node_ids = row.get("node_ids") or []
        if not rendition_id or not node_ids:
            return None
        spans = await uow.renditions.list_spans(workspace_id, UUID(str(rendition_id)))
        for span in spans:
            if span.node_id in node_ids:
                return span.id
        return None


def _mint_handle(*, release_id: UUID, chunk_key: str, span_id: UUID | None) -> str:
    """Opaque, server-minted citation handle.

    Not a database id: a handle leaks nothing, and an invented handle cannot
    accidentally resolve to a real row.
    """
    digest = sha256_text(f"{release_id}|{chunk_key}|{span_id or ''}")
    return f"E{digest[:10]}"


async def work_label(uow: Any, workspace_id: UUID, work_id: UUID) -> dict[str, Any]:
    """What a reader needs to name a paper and find it: title, authors, journal, ids.

    A publisher reconciles these from its source assertions; a reader has none,
    only what the snapshot carried (`application/archive_import.py`).
    """
    from lab_assistant.application.reconciliation import author_names, canonical_metadata

    assertions = await uow.observations.list_assertions(workspace_id, work_id=work_id)
    metadata = canonical_metadata(list(assertions))
    identifiers = await uow.works.list_identifiers(workspace_id, work_id)
    label = None
    found: dict[str, str] = {}
    for identifier in identifiers:
        scheme = getattr(identifier.scheme, "value", identifier.scheme)
        if label is None and getattr(identifier.scheme, "is_strong", False):
            label = f"{scheme}:{identifier.value_display}"
        if scheme in ("doi", "pmid", "pmcid") and scheme not in found:
            found[scheme] = identifier.value_display
    year = metadata.get("year")
    title = metadata.get("title")
    journal = metadata.get("container_title") or metadata.get("journal")
    authors = author_names(metadata.get("authors") or ())
    if title is None and not assertions:
        imported = await uow.imports.get_work_metadata(workspace_id, work_id)
        if imported is not None:
            title = imported.get("title")
            year = imported.get("publication_year")
            journal = imported.get("container_title")
            authors = [str(name) for name in imported.get("authors") or ()]
    return {
        "title": title,
        "year": int(year) if isinstance(year, int) else None,
        "source_label": label,
        "journal": journal if isinstance(journal, str) else None,
        "authors": authors,
        "doi": found.get("doi"),
        "pmid": found.get("pmid"),
        "pmcid": found.get("pmcid"),
    }


def _locator_label(row: dict[str, Any]) -> str:
    parts: list[str] = []
    if row.get("section_label"):
        parts.append(str(row["section_label"]))
    if row.get("page") is not None:
        parts.append(f"p.{row['page']}")
    if row.get("chunk_type") == "table_row":
        parts.append("table row")
    return " · ".join(parts) or "document"


def _bounded_excerpt(text: str, *, limit: int = 240) -> str:
    """Bounded excerpt for material the caller may not see in full."""
    if len(text) <= limit:
        return text
    return f"{text[:limit].rstrip()}…"


async def _from_abstract(
    uow: Any, workspace_id: UUID, rendition_id: Any, seen: dict[str, bool]
) -> bool:
    """Whether a retrieved row comes from an abstract standing in for a full text."""
    if not rendition_id:
        return False
    key = str(rendition_id)
    if key not in seen:
        rendition = await uow.renditions.get_rendition(workspace_id, UUID(key))
        asset = (
            await uow.assets.get_asset(workspace_id, rendition.asset_id)
            if rendition is not None
            else None
        )
        seen[key] = asset is not None and is_abstract(asset)
    return seen[key]
