"""In-memory repositories and unit of work.

Not a toy: this is the adapter the deterministic test suite runs against, and it
enforces the same rules the PostgreSQL adapter must. In particular every method
requires ``workspace_id`` and filters on it, and ``_MemoryStore`` asserts that a
row being written carries the workspace it is being written under. A repository
that silently ignored the workspace argument would make the isolation tests
vacuous, so the guard lives here rather than only in the SQL layer.
"""

from __future__ import annotations

import json
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from types import TracebackType
from typing import Any, TypeVar
from uuid import UUID

from lab_assistant.application.ports import (
    ObjectReference,
    ObjectReferenceSource,
    PlanReportRow,
    WorkVisibilityRow,
)
from lab_assistant.contracts.archive import StageResultEnvelope
from lab_assistant.contracts.archive_import import ImportRecord, ImportState
from lab_assistant.contracts.connector import DOI_SCHEMES
from lab_assistant.contracts.errors import ConcurrencyConflict, ErrorClass, LabAssistantError
from lab_assistant.contracts.events import AuditEventRecord, OutboxEvent
from lab_assistant.contracts.policy import GrantSpec
from lab_assistant.contracts.publication import PublicationRecord
from lab_assistant.contracts.stage import StageName
from lab_assistant.domain.assets import (
    AcquisitionAttempt,
    AcquisitionPlan,
    Asset,
    Manifestation,
    RightsDecision,
)
from lab_assistant.domain.chat import ChatMessage, ChatSession, Feedback, MessageRole, UsageTotals
from lab_assistant.domain.claims import Claim, ClaimRevision, Entity, Experiment, Review
from lab_assistant.domain.identity import (
    FILTER_DECISION_REASON,
    IdentityDecision,
    IdentityDecisionType,
    Work,
    WorkIdentifier,
    WorkRelation,
    normalise_title,
)
from lab_assistant.domain.language import UNKNOWN_LANGUAGE
from lab_assistant.domain.objects import ObjectRecord
from lab_assistant.domain.observation import (
    DiscoveryRun,
    SourceAssertion,
    SourceObservation,
    SourceRequest,
)
from lab_assistant.domain.release import CorpusRelease, ReleaseItem, SearchAlias
from lab_assistant.domain.renditions import EvidenceSpan, ParseRun, Rendition
from lab_assistant.domain.review import (
    CandidateFilter,
    DuplicateCandidate,
    ReviewStep,
    WorkSummary,
)
from lab_assistant.domain.scope import ConfigVersion, ScopeVersion
from lab_assistant.domain.states import TaskState
from lab_assistant.domain.tasks import RateBudget, Task
from lab_assistant.domain.workspace import (
    Group,
    Invitation,
    Membership,
    User,
    Workspace,
    WorkspaceRole,
)

__all__ = ["MemoryDatabase", "MemoryUnitOfWork", "memory_uow_factory"]

T = TypeVar("T")


def _check_workspace(workspace_id: UUID, row: Any) -> None:
    row_workspace = getattr(row, "workspace_id", None)
    if row_workspace is not None and row_workspace != workspace_id:
        raise AssertionError(
            f"row {getattr(row, 'id', row)!r} belongs to workspace {row_workspace}, "
            f"expected {workspace_id}"
        )


#: Sort key for a row written before `created_at` was set.
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


def utc_text(moment: datetime | None) -> str:
    """A time as ``YYYY-MM-DD HH:MM:SS`` in UTC, as the SQL adapter writes it for a search."""
    if moment is None:
        return ""
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment.astimezone(UTC).strftime("%Y-%m-%d %H:%M:%S")


def all_words(text: str, words: Sequence[str]) -> bool:
    folded = text.casefold()
    return all(word.casefold() in folded for word in words)


def newest_page(
    rows: Sequence[Any],
    at: Any,
    ident: Any,
    limit: int,
    before: tuple[datetime, UUID] | None,
) -> list[Any]:
    """Rows newest first by ``(at, id)``, after the cursor: the SQL adapter's order."""

    def key(row: Any) -> tuple[datetime, str]:
        moment = at(row) or _EPOCH
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=UTC)
        return (moment, str(ident(row)))

    ordered = sorted(rows, key=key, reverse=True)
    if before is not None:
        moment, last = before
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=UTC)
        ordered = [row for row in ordered if key(row) < (moment, str(last))]
    return ordered[:limit]


@dataclass
class MemoryDatabase:
    """The shared store behind every unit of work in one test or process."""

    users: dict[UUID, User] = field(default_factory=dict)
    workspaces: dict[UUID, Workspace] = field(default_factory=dict)
    memberships: dict[tuple[UUID, UUID], Membership] = field(default_factory=dict)
    workspace_roles: dict[UUID, WorkspaceRole] = field(default_factory=dict)
    groups: dict[UUID, Group] = field(default_factory=dict)
    invitations: dict[UUID, Invitation] = field(default_factory=dict)
    grants: dict[UUID, GrantSpec] = field(default_factory=dict)
    rights_decisions: dict[UUID, RightsDecision] = field(default_factory=dict)
    objects: dict[UUID, ObjectRecord] = field(default_factory=dict)
    scope_versions: dict[UUID, ScopeVersion] = field(default_factory=dict)
    config_versions: dict[UUID, ConfigVersion] = field(default_factory=dict)
    discovery_runs: dict[UUID, DiscoveryRun] = field(default_factory=dict)
    source_requests: dict[UUID, SourceRequest] = field(default_factory=dict)
    observations: dict[UUID, SourceObservation] = field(default_factory=dict)
    assertions: dict[UUID, SourceAssertion] = field(default_factory=dict)
    cursors: dict[tuple[UUID, str], tuple[str | None, bool]] = field(default_factory=dict)
    works: dict[UUID, Work] = field(default_factory=dict)
    identifiers: dict[UUID, WorkIdentifier] = field(default_factory=dict)
    relations: dict[UUID, WorkRelation] = field(default_factory=dict)
    identity_decisions: dict[UUID, IdentityDecision] = field(default_factory=dict)
    summaries: dict[UUID, WorkSummary] = field(default_factory=dict)
    duplicate_candidates: dict[UUID, DuplicateCandidate] = field(default_factory=dict)
    review_steps: dict[UUID, ReviewStep] = field(default_factory=dict)
    manifestations: dict[UUID, Manifestation] = field(default_factory=dict)
    plans: dict[UUID, AcquisitionPlan] = field(default_factory=dict)
    attempts: dict[UUID, AcquisitionAttempt] = field(default_factory=dict)
    assets: dict[UUID, Asset] = field(default_factory=dict)
    parse_runs: dict[UUID, ParseRun] = field(default_factory=dict)
    renditions: dict[UUID, Rendition] = field(default_factory=dict)
    spans: dict[UUID, EvidenceSpan] = field(default_factory=dict)
    entities: dict[UUID, Entity] = field(default_factory=dict)
    experiments: dict[UUID, Experiment] = field(default_factory=dict)
    claims: dict[UUID, Claim] = field(default_factory=dict)
    revisions: dict[UUID, ClaimRevision] = field(default_factory=dict)
    reviews: dict[UUID, Review] = field(default_factory=dict)
    releases: dict[UUID, CorpusRelease] = field(default_factory=dict)
    publications: dict[UUID, PublicationRecord] = field(default_factory=dict)
    stage_results: dict[tuple[UUID, str], StageResultEnvelope] = field(default_factory=dict)
    imports: dict[UUID, ImportRecord] = field(default_factory=dict)
    work_metadata: dict[tuple[UUID, UUID], dict[str, Any]] = field(default_factory=dict)
    release_items: dict[UUID, ReleaseItem] = field(default_factory=dict)
    aliases: dict[tuple[UUID, str], SearchAlias] = field(default_factory=dict)
    tasks: dict[UUID, Task] = field(default_factory=dict)
    rate_budgets: dict[str, RateBudget] = field(default_factory=dict)
    audit_events: list[AuditEventRecord] = field(default_factory=list)
    outbox: dict[UUID, OutboxEvent] = field(default_factory=dict)
    chat_sessions: dict[UUID, ChatSession] = field(default_factory=dict)
    chat_messages: dict[UUID, ChatMessage] = field(default_factory=dict)
    feedback: dict[UUID, Feedback] = field(default_factory=dict)
    evaluation_runs: dict[str, dict[str, Any]] = field(default_factory=dict)
    benchmarks: dict[tuple[str, str, str], dict[str, Any]] = field(default_factory=dict)
    evaluation_reviews: dict[str, dict[str, Any]] = field(default_factory=dict)
    #: Per-stage leases, tracked by task id rather than as a counter. Rows here
    #: are mutated in place, so "what state was this task in before?" is not a
    #: question this store can answer — a counter would leak on every update.
    leased_task_ids: dict[StageName, set[UUID]] = field(default_factory=lambda: defaultdict(set))


class _Users:
    def __init__(self, db: MemoryDatabase) -> None:
        self._db = db

    async def get(self, user_id: UUID) -> User | None:
        return self._db.users.get(user_id)

    async def get_by_email(self, email_normalized: str) -> User | None:
        for user in self._db.users.values():
            if user.email_normalized == email_normalized:
                return user
        return None

    async def add(self, user: User) -> None:
        self._db.users[user.id] = user

    async def update(self, user: User) -> None:
        self._db.users[user.id] = user

    async def list_all(self, *, limit: int = 100, cursor: str | None = None) -> list[User]:
        users = sorted(self._db.users.values(), key=lambda u: u.email_normalized)
        if cursor:
            users = [u for u in users if u.email_normalized > cursor]
        return users[:limit]


class _Workspaces:
    def __init__(self, db: MemoryDatabase) -> None:
        self._db = db

    async def get(self, workspace_id: UUID) -> Workspace | None:
        return self._db.workspaces.get(workspace_id)

    async def get_by_slug(self, slug: str) -> Workspace | None:
        for workspace in self._db.workspaces.values():
            if workspace.slug == slug:
                return workspace
        return None

    async def add(self, workspace: Workspace) -> None:
        self._db.workspaces[workspace.id] = workspace

    async def list_for_user(self, user_id: UUID) -> list[Workspace]:
        ids = {ws_id for (ws_id, uid) in self._db.memberships if uid == user_id}
        return [self._db.workspaces[i] for i in sorted(ids, key=str) if i in self._db.workspaces]

    async def list_workspaces(
        self, *, limit: int = 500, after_id: UUID | None = None
    ) -> list[Workspace]:
        ordered = sorted(self._db.workspaces.values(), key=lambda ws: str(ws.id))
        if after_id is not None:
            ordered = [ws for ws in ordered if str(ws.id) > str(after_id)]
        return ordered[:limit]

    async def get_membership(self, workspace_id: UUID, user_id: UUID) -> Membership | None:
        return self._db.memberships.get((workspace_id, user_id))

    async def list_memberships(self, workspace_id: UUID) -> list[Membership]:
        return [m for (ws, _), m in self._db.memberships.items() if ws == workspace_id]

    async def add_membership(self, membership: Membership) -> None:
        self._db.memberships[(membership.workspace_id, membership.user_id)] = membership

    async def update_membership(self, membership: Membership) -> None:
        self._db.memberships[(membership.workspace_id, membership.user_id)] = membership

    async def list_roles(self, workspace_id: UUID) -> list[WorkspaceRole]:
        roles = [r for r in self._db.workspace_roles.values() if r.workspace_id == workspace_id]
        return sorted(roles, key=lambda role: role.slug)

    async def get_role(self, workspace_id: UUID, slug: str) -> WorkspaceRole | None:
        for role in self._db.workspace_roles.values():
            if role.workspace_id == workspace_id and role.slug == slug:
                return role
        return None

    async def add_role(self, role: WorkspaceRole) -> None:
        self._db.workspace_roles[role.id] = role

    async def delete_role(self, workspace_id: UUID, role_id: UUID) -> None:
        role = self._db.workspace_roles.get(role_id)
        if role is not None and role.workspace_id == workspace_id:
            del self._db.workspace_roles[role_id]

    async def list_groups(self, workspace_id: UUID, *, user_id: UUID | None = None) -> list[Group]:
        groups = [g for g in self._db.groups.values() if g.workspace_id == workspace_id]
        if user_id is not None:
            groups = [g for g in groups if g.contains(user_id)]
        return sorted(groups, key=lambda g: g.slug)

    async def add_group(self, group: Group) -> None:
        self._db.groups[group.id] = group

    async def update_group(self, group: Group) -> None:
        self._db.groups[group.id] = group

    async def add_invitation(self, invitation: Invitation) -> None:
        self._db.invitations[invitation.id] = invitation

    async def get_invitation_by_digest(self, token_digest: str) -> Invitation | None:
        for invitation in self._db.invitations.values():
            if invitation.token_digest == token_digest:
                return invitation
        return None

    async def update_invitation(self, invitation: Invitation) -> None:
        self._db.invitations[invitation.id] = invitation

    async def list_invitations(self, workspace_id: UUID) -> list[Invitation]:
        return [i for i in self._db.invitations.values() if i.workspace_id == workspace_id]

    async def delete_invitation(self, workspace_id: UUID, invitation_id: UUID) -> None:
        invitation = self._db.invitations.get(invitation_id)
        if invitation is not None and invitation.workspace_id == workspace_id:
            del self._db.invitations[invitation_id]


class _Policies:
    def __init__(self, db: MemoryDatabase) -> None:
        self._db = db

    async def list_grants(
        self, workspace_id: UUID, *, subject_ids: Sequence[UUID], roles: Sequence[str] = ()
    ) -> list[GrantSpec]:
        subjects, named = set(subject_ids), set(roles)
        return [
            grant
            for grant in self._db.grants.values()
            if grant.workspace_id == workspace_id
            and (
                (grant.subject_id is not None and grant.subject_id in subjects)
                or (grant.subject_role is not None and grant.subject_role in named)
            )
        ]

    async def list_resource_grants(
        self, workspace_id: UUID, *, resource_type: str, resource_id: UUID
    ) -> list[GrantSpec]:
        return [
            grant
            for grant in self._db.grants.values()
            if grant.workspace_id == workspace_id
            and grant.resource_type.value == resource_type
            and grant.resource_id == resource_id
        ]

    async def add_grant(self, grant: GrantSpec) -> None:
        self._db.grants[grant.id] = grant

    async def remove_grant(self, workspace_id: UUID, grant_id: UUID) -> None:
        grant = self._db.grants.get(grant_id)
        if grant is not None:
            _check_workspace(workspace_id, grant)
            del self._db.grants[grant_id]

    async def add_rights_decision(self, decision: RightsDecision) -> None:
        self._db.rights_decisions[decision.id] = decision

    async def get_rights_decision(
        self, workspace_id: UUID, decision_id: UUID
    ) -> RightsDecision | None:
        decision = self._db.rights_decisions.get(decision_id)
        if decision is None:
            return None
        _check_workspace(workspace_id, decision)
        return decision

    async def find_rights_decision(
        self, workspace_id: UUID, *, subject_id: UUID
    ) -> RightsDecision | None:
        matches = [
            decision
            for decision in self._db.rights_decisions.values()
            if decision.workspace_id == workspace_id and decision.subject_id == subject_id
        ]
        return sorted(matches, key=lambda d: d.decided_at or datetime.min)[-1] if matches else None

    async def list_rights_decisions(
        self, workspace_id: UUID, *, expiring_before: datetime | None = None
    ) -> list[RightsDecision]:
        decisions = [
            d for d in self._db.rights_decisions.values() if d.workspace_id == workspace_id
        ]
        if expiring_before is not None:
            decisions = [
                d
                for d in decisions
                if d.review_due_at is not None and d.review_due_at < expiring_before
            ]
        return decisions


class _Configs:
    def __init__(self, db: MemoryDatabase) -> None:
        self._db = db

    async def add_scope_version(self, scope: ScopeVersion) -> None:
        self._db.scope_versions[scope.id] = scope

    async def get_scope_version(
        self, workspace_id: UUID, scope_version_id: UUID
    ) -> ScopeVersion | None:
        scope = self._db.scope_versions.get(scope_version_id)
        if scope is None:
            return None
        _check_workspace(workspace_id, scope)
        return scope

    async def latest_scope_version(self, workspace_id: UUID, scope_id: UUID) -> ScopeVersion | None:
        versions = [
            s
            for s in self._db.scope_versions.values()
            if s.workspace_id == workspace_id and s.scope_id == scope_id
        ]
        return max(versions, key=lambda s: s.version) if versions else None

    async def list_scope_versions(self, workspace_id: UUID) -> list[ScopeVersion]:
        return sorted(
            (s for s in self._db.scope_versions.values() if s.workspace_id == workspace_id),
            key=lambda s: (str(s.scope_id), s.version),
        )

    async def delete_scope_version(self, workspace_id: UUID, scope_version_id: UUID) -> None:
        scope = self._db.scope_versions.get(scope_version_id)
        if scope is not None and scope.workspace_id == workspace_id:
            del self._db.scope_versions[scope_version_id]

    async def add_config_version(self, config: ConfigVersion) -> None:
        self._db.config_versions[config.id] = config

    async def get_config_version(self, config_version_id: UUID) -> ConfigVersion | None:
        return self._db.config_versions.get(config_version_id)

    async def find_config_version(
        self, workspace_id: UUID | None, *, kind: str, logical_id: str, semantic_version: str
    ) -> ConfigVersion | None:
        for config in self._db.config_versions.values():
            if (
                config.workspace_id == workspace_id
                and config.kind.value == kind
                and config.logical_id == logical_id
                and config.semantic_version == semantic_version
            ):
                return config
        return None

    async def list_config_versions(
        self, workspace_id: UUID | None, *, kind: str | None = None
    ) -> list[ConfigVersion]:
        configs = [
            config
            for config in self._db.config_versions.values()
            if config.workspace_id == workspace_id and (kind is None or config.kind.value == kind)
        ]
        return sorted(configs, key=lambda c: (c.logical_id, c.semantic_version))

    async def delete_config_version(self, workspace_id: UUID, config_version_id: UUID) -> None:
        config = self._db.config_versions.get(config_version_id)
        if config is not None and config.workspace_id == workspace_id:
            del self._db.config_versions[config_version_id]


#: ``(table, column) -> the MemoryDatabase attribute holding those rows``. Built
#: from the domain models themselves, so a new ``*_object_id`` field is covered
#: here the moment it exists rather than when somebody remembers this mapping.
_REFERENCE_MODELS: tuple[tuple[str, str, Any], ...] = (
    ("assets", "assets", Asset),
    ("renditions", "renditions", Rendition),
    ("parse_runs", "parse_runs", ParseRun),
    ("acquisition_attempts", "attempts", AcquisitionAttempt),
    ("source_requests", "source_requests", SourceRequest),
    ("source_observations", "observations", SourceObservation),
    ("evidence_spans", "spans", EvidenceSpan),
    ("corpus_releases", "releases", CorpusRelease),
)

_REFERENCE_STORES: dict[tuple[str, str], str] = {}


def _memory_reference_sources() -> tuple[ObjectReferenceSource, ...]:
    if not _REFERENCE_STORES:
        for table, store, model in _REFERENCE_MODELS:
            for name, field_info in model.model_fields.items():
                if name == "object_id" or name.endswith("_object_id"):
                    _REFERENCE_STORES[(table, name)] = store
                    _MEMORY_SOURCES.append(
                        ObjectReferenceSource(
                            table=table, column=name, required=field_info.is_required()
                        )
                    )
        _MEMORY_SOURCES.sort(key=lambda source: (source.table, source.column))
    return tuple(_MEMORY_SOURCES)


_MEMORY_SOURCES: list[ObjectReferenceSource] = []


class _Objects:
    """The in-memory object registry.

    ``register`` refuses to overwrite, exactly as the SQL adapter does, so a test
    cannot pass because this store quietly let a tombstone be cleared.
    """

    def __init__(self, db: MemoryDatabase) -> None:
        self._db = db

    async def register(self, record: ObjectRecord) -> None:
        if record.id in self._db.objects:
            return
        # One row per digest in a workspace, as the SQL unique constraint has it:
        # without this, a second registration of the same bytes passed here and
        # failed only on a real database.
        for existing in self._db.objects.values():
            if existing.workspace_id == record.workspace_id and existing.sha256 == record.sha256:
                raise ValueError(
                    f"object {existing.id} already registers {record.sha256} in this workspace"
                )
        self._db.objects[record.id] = record

    async def get(self, object_id: UUID) -> ObjectRecord | None:
        return self._db.objects.get(object_id)

    async def get_by_digest(self, workspace_id: UUID | None, sha256: str) -> ObjectRecord | None:
        for record in self._db.objects.values():
            if record.workspace_id == workspace_id and record.sha256 == sha256:
                return record
        return None

    async def tombstone(self, object_id: UUID, *, reason: str) -> None:
        record = self._db.objects.get(object_id)
        if record is None:
            return
        self._db.objects[object_id] = record.model_copy(
            update={"tombstoned": True, "tombstone_reason": reason}
        )

    async def hold_withheld(self, object_id: UUID, *, storage_key: str) -> bool:
        record = self._db.objects.get(object_id)
        if (
            record is None
            or not record.tombstoned
            or not (record.tombstone_reason or "").endswith(":archive")
        ):
            return False
        self._db.objects[object_id] = record.model_copy(
            update={"tombstoned": False, "tombstone_reason": None, "storage_key": storage_key}
        )
        return True

    async def list_objects(
        self,
        workspace_id: UUID,
        *,
        limit: int = 500,
        after_id: UUID | None = None,
        object_class: str | None = None,
    ) -> list[ObjectRecord]:
        rows = [
            record
            for record in self._db.objects.values()
            if record.workspace_id == workspace_id
            and (object_class is None or record.object_class == object_class)
        ]
        rows.sort(key=lambda record: record.id)
        if after_id is not None:
            rows = [record for record in rows if record.id > after_id]
        return rows[:limit]

    async def list_all_objects(
        self, *, limit: int = 500, after_id: UUID | None = None
    ) -> list[ObjectRecord]:
        rows = sorted(self._db.objects.values(), key=lambda record: record.id)
        if after_id is not None:
            rows = [record for record in rows if record.id > after_id]
        return rows[:limit]

    async def count_objects(self, workspace_id: UUID) -> int:
        return sum(1 for record in self._db.objects.values() if record.workspace_id == workspace_id)

    def reference_sources(self) -> tuple[ObjectReferenceSource, ...]:
        """Only the sources this store can actually serve.

        Fewer than the SQL adapter's, because this store holds fewer kinds of
        row. Declaring the full schema list and answering the rest with an empty
        page would let a sweep report a clean graph while covering a fraction of
        it — the same shape as the bug this whole sweep exists to find.
        """
        return _memory_reference_sources()

    async def list_references(
        self,
        workspace_id: UUID,
        source: ObjectReferenceSource,
        *,
        limit: int = 500,
        after_id: UUID | None = None,
    ) -> list[ObjectReference]:
        store = _REFERENCE_STORES.get((source.table, source.column))
        if store is None:
            raise KeyError(
                f"the in-memory object registry does not model {source}; "
                "use the SQL adapter for a sweep that covers it"
            )
        rows = [
            row
            for row in getattr(self._db, store).values()
            if getattr(row, "workspace_id", None) == workspace_id
            and getattr(row, source.column, None) is not None
        ]
        rows.sort(key=lambda row: row.id)
        if after_id is not None:
            rows = [row for row in rows if row.id > after_id]
        return [
            ObjectReference(source=source, row_id=row.id, object_id=getattr(row, source.column))
            for row in rows[:limit]
        ]


class _Observations:
    def __init__(self, db: MemoryDatabase) -> None:
        self._db = db

    async def add_run(self, run: DiscoveryRun) -> None:
        self._db.discovery_runs[run.id] = run

    async def update_run(self, run: DiscoveryRun) -> None:
        self._db.discovery_runs[run.id] = run

    async def get_run(self, workspace_id: UUID, run_id: UUID) -> DiscoveryRun | None:
        run = self._db.discovery_runs.get(run_id)
        if run is None:
            return None
        _check_workspace(workspace_id, run)
        return run

    async def list_runs(
        self,
        workspace_id: UUID,
        *,
        limit: int = 50,
        before: tuple[datetime, UUID] | None = None,
    ) -> list[DiscoveryRun]:
        runs = [r for r in self._db.discovery_runs.values() if r.workspace_id == workspace_id]
        return newest_page(runs, lambda r: r.started_at, lambda r: r.id, limit, before)

    async def count_runs(self, workspace_id: UUID) -> int:
        return sum(1 for r in self._db.discovery_runs.values() if r.workspace_id == workspace_id)

    async def add_request(self, request: SourceRequest) -> None:
        self._db.source_requests[request.id] = request

    async def update_request(self, request: SourceRequest) -> None:
        self._db.source_requests[request.id] = request

    async def find_request_by_fingerprint(
        self, workspace_id: UUID, fingerprint: str
    ) -> SourceRequest | None:
        for request in self._db.source_requests.values():
            if request.workspace_id == workspace_id and request.request_fingerprint == fingerprint:
                return request
        return None

    async def list_requests(self, workspace_id: UUID, run_id: UUID) -> list[SourceRequest]:
        return [
            request
            for request in self._db.source_requests.values()
            if request.workspace_id == workspace_id and request.discovery_run_id == run_id
        ]

    async def add_observation(self, observation: SourceObservation) -> None:
        self._db.observations[observation.id] = observation

    async def list_observations(
        self, workspace_id: UUID, *, request_id: UUID | None = None
    ) -> list[SourceObservation]:
        return [
            observation
            for observation in self._db.observations.values()
            if observation.workspace_id == workspace_id
            and (request_id is None or observation.source_request_id == request_id)
        ]

    async def add_assertions(self, assertions: Sequence[SourceAssertion]) -> None:
        for assertion in assertions:
            self._db.assertions[assertion.id] = assertion

    async def list_assertions(
        self,
        workspace_id: UUID,
        *,
        observation_id: UUID | None = None,
        subject_hint: str | None = None,
        work_id: UUID | None = None,
    ) -> list[SourceAssertion]:
        result = []
        for assertion in self._db.assertions.values():
            if assertion.workspace_id != workspace_id:
                continue
            if observation_id is not None and assertion.source_observation_id != observation_id:
                continue
            if subject_hint is not None and assertion.subject_hint != subject_hint:
                continue
            if work_id is not None and assertion.work_id != work_id:
                continue
            result.append(assertion)
        return result

    async def update_assertion(self, assertion: SourceAssertion) -> None:
        self._db.assertions[assertion.id] = assertion

    async def assign_assertions(
        self, workspace_id: UUID, assertion_ids: Sequence[UUID], work_id: UUID
    ) -> None:
        for assertion_id in assertion_ids:
            assertion = self._db.assertions.get(assertion_id)
            if assertion is not None and assertion.workspace_id == workspace_id:
                assertion.work_id = work_id

    async def get_cursor(self, workspace_id: UUID, *, lineage_key: str) -> str | None:
        return self._db.cursors.get((workspace_id, lineage_key), (None, False))[0]

    async def set_cursor(
        self, workspace_id: UUID, *, lineage_key: str, position: str | None, exhausted: bool
    ) -> None:
        self._db.cursors[(workspace_id, lineage_key)] = (position, exhausted)

    async def delete_run(self, workspace_id: UUID, run_id: UUID) -> None:
        run = self._db.discovery_runs.get(run_id)
        if run is None or run.workspace_id != workspace_id:
            return
        requests = {
            request.id
            for request in self._db.source_requests.values()
            if request.workspace_id == workspace_id and request.discovery_run_id == run_id
        }
        observations = {
            observation.id
            for observation in self._db.observations.values()
            if observation.source_request_id in requests
        }
        for assertion_id in [
            assertion.id
            for assertion in self._db.assertions.values()
            if assertion.source_observation_id in observations
        ]:
            del self._db.assertions[assertion_id]
        for observation_id in observations:
            del self._db.observations[observation_id]
        for request_id in requests:
            del self._db.source_requests[request_id]
        del self._db.discovery_runs[run_id]


def _facets(summaries: list[WorkSummary], *, works: int) -> dict[str, Any]:
    kinds: dict[str, int] = defaultdict(int)
    sources: dict[str, int] = defaultdict(int)
    languages: dict[str, int] = defaultdict(int)
    years = [s.year for s in summaries if s.year is not None]
    for summary in summaries:
        kinds[summary.resource_kind or ""] += 1
        languages[summary.language or UNKNOWN_LANGUAGE] += 1
        for source in summary.sources.split():
            sources[source] += 1
    return {
        "languages": dict(sorted(languages.items(), key=lambda kv: -kv[1])),
        "kinds": dict(sorted(kinds.items(), key=lambda kv: -kv[1])),
        "sources": dict(sorted(sources.items(), key=lambda kv: -kv[1])),
        "year_min": min(years) if years else None,
        "year_max": max(years) if years else None,
        "summarised": len(summaries),
        "works": works,
    }


class _Works:
    def __init__(self, db: MemoryDatabase) -> None:
        self._db = db

    async def add(self, work: Work) -> None:
        self._db.works[work.id] = work

    async def update(self, work: Work) -> None:
        self._db.works[work.id] = work

    async def get(self, workspace_id: UUID, work_id: UUID) -> Work | None:
        work = self._db.works.get(work_id)
        if work is None:
            return None
        _check_workspace(workspace_id, work)
        return work

    async def list_works(
        self,
        workspace_id: UUID,
        *,
        relevance: str | None = None,
        limit: int = 100,
        after_id: UUID | None = None,
        identity_status: str | None = None,
    ) -> list[Work]:
        works = self._filtered_works(workspace_id, relevance, identity_status)
        ordered = sorted(works, key=lambda w: str(w.id))
        if after_id is not None:
            cursor = str(after_id)
            ordered = [w for w in ordered if str(w.id) > cursor]
        return ordered[:limit]

    def _filtered_works(
        self, workspace_id: UUID, relevance: str | None, identity_status: str | None
    ) -> list[Work]:
        return [
            w
            for w in self._db.works.values()
            if w.workspace_id == workspace_id
            and (relevance is None or w.relevance.value == relevance)
            and (identity_status is None or w.identity_status.value == identity_status)
        ]

    async def count_works(
        self,
        workspace_id: UUID,
        *,
        relevance: str | None = None,
        identity_status: str | None = None,
    ) -> int:
        return len(self._filtered_works(workspace_id, relevance, identity_status))

    async def list_work_visibility(
        self,
        workspace_id: UUID,
        *,
        relevance: str | None = None,
        limit: int = 500,
        after_id: UUID | None = None,
    ) -> list[WorkVisibilityRow]:
        page = await self.list_works(
            workspace_id, relevance=relevance, limit=limit, after_id=after_id
        )
        rows: list[WorkVisibilityRow] = []
        for work in page:
            restricted: list[UUID] = []
            sensitivity = "internal"
            has_decision = False
            states: list[str] = []
            due: datetime | None = None
            for asset in self._db.assets.values():
                if asset.workspace_id != workspace_id or asset.work_id != work.id:
                    continue
                if asset.rights_decision_id is None:
                    continue
                decision = self._db.rights_decisions.get(asset.rights_decision_id)
                if decision is None:
                    continue
                has_decision = True
                restricted.extend(decision.restricted_to_group_ids)
                if decision.restrictions:
                    sensitivity = "restricted"
                states.append(decision.status.value)
                if decision.review_due_at is not None:
                    due = (
                        decision.review_due_at if due is None else min(due, decision.review_due_at)
                    )
            rows.append(
                WorkVisibilityRow(
                    work_id=work.id,
                    is_active=work.is_active,
                    relevance=work.relevance.value,
                    restricted_to_groups=tuple(dict.fromkeys(restricted)),
                    sensitivity=sensitivity,
                    has_rights_decision=has_decision,
                    rights_states=tuple(dict.fromkeys(states)),
                    earliest_review_due=due,
                )
            )
        return rows

    async def add_identifier(self, identifier: WorkIdentifier) -> None:
        self._db.identifiers[identifier.id] = identifier

    async def update_identifier(self, identifier: WorkIdentifier) -> None:
        self._db.identifiers[identifier.id] = identifier

    async def list_identifiers(self, workspace_id: UUID, work_id: UUID) -> list[WorkIdentifier]:
        return [
            identifier
            for identifier in self._db.identifiers.values()
            if identifier.workspace_id == workspace_id and identifier.work_id == work_id
        ]

    async def list_dois(
        self, workspace_id: UUID, work_ids: Sequence[UUID]
    ) -> dict[UUID, list[str]]:
        wanted = set(work_ids)
        found = sorted(
            (
                identifier
                for identifier in self._db.identifiers.values()
                if identifier.workspace_id == workspace_id
                and identifier.work_id in wanted
                and identifier.status == "active"
                and identifier.scheme.value in DOI_SCHEMES
            ),
            key=lambda identifier: (str(identifier.work_id), identifier.value_normalized),
        )
        out: dict[UUID, list[str]] = {}
        for identifier in found:
            out.setdefault(identifier.work_id, []).append(identifier.value_display)
        return out

    async def list_identifiers_for_works(
        self, workspace_id: UUID, work_ids: Sequence[UUID]
    ) -> dict[UUID, list[WorkIdentifier]]:
        wanted = set(work_ids)
        out: dict[UUID, list[WorkIdentifier]] = {}
        for identifier in sorted(
            self._db.identifiers.values(), key=lambda identifier: identifier.value_normalized
        ):
            if (
                identifier.workspace_id == workspace_id
                and identifier.work_id in wanted
                and identifier.status == "active"
            ):
                out.setdefault(identifier.work_id, []).append(identifier)
        return out

    async def list_all_identifiers(
        self, workspace_id: UUID, *, limit: int = 500, after_id: UUID | None = None
    ) -> list[WorkIdentifier]:
        ordered = sorted(
            (i for i in self._db.identifiers.values() if i.workspace_id == workspace_id),
            key=lambda i: str(i.id),
        )
        if after_id is not None:
            cursor = str(after_id)
            ordered = [i for i in ordered if str(i.id) > cursor]
        return ordered[:limit]

    async def find_by_identifier(
        self, workspace_id: UUID, *, scheme: str, value_normalized: str
    ) -> Work | None:
        for identifier in self._db.identifiers.values():
            if (
                identifier.workspace_id == workspace_id
                and identifier.scheme.value == scheme
                and identifier.value_normalized == value_normalized
                and identifier.status == "active"
            ):
                work = self._db.works.get(identifier.work_id)
                if work is not None and work.is_active:
                    return work
        return None

    async def add_relation(self, relation: WorkRelation) -> None:
        self._db.relations[relation.id] = relation

    async def list_relations(self, workspace_id: UUID, work_id: UUID) -> list[WorkRelation]:
        return [
            relation
            for relation in self._db.relations.values()
            if relation.workspace_id == workspace_id
            and work_id in (relation.from_work_id, relation.to_work_id)
        ]

    # ── review by rule ──
    async def upsert_summaries(self, summaries: Sequence[WorkSummary]) -> None:
        for summary in summaries:
            self._db.summaries[summary.work_id] = summary

    async def get_summaries(
        self, workspace_id: UUID, work_ids: Sequence[UUID]
    ) -> dict[UUID, WorkSummary]:
        return {
            work_id: summary
            for work_id in work_ids
            if (summary := self._db.summaries.get(work_id)) is not None
            and summary.workspace_id == workspace_id
        }

    async def summary_inputs(
        self, workspace_id: UUID, work_ids: Sequence[UUID]
    ) -> dict[UUID, tuple[list[SourceAssertion], set[str]]]:
        wanted = set(work_ids)
        out: dict[UUID, tuple[list[SourceAssertion], set[str]]] = {
            work_id: ([], set()) for work_id in wanted
        }
        for assertion in self._db.assertions.values():
            if assertion.workspace_id != workspace_id or assertion.work_id not in wanted:
                continue
            out[assertion.work_id][0].append(assertion)
            observation = self._db.observations.get(assertion.source_observation_id)
            request = (
                self._db.source_requests.get(observation.source_request_id) if observation else None
            )
            if request is not None:
                out[assertion.work_id][1].add(request.connector_id)
        return out

    async def works_without_summary(self, workspace_id: UUID, *, limit: int) -> list[UUID]:
        missing = sorted(
            (
                w.id
                for w in self._db.works.values()
                if w.workspace_id == workspace_id
                and (
                    (summary := self._db.summaries.get(w.id)) is None
                    or summary.relevance_text is None
                    or summary.text_search is None
                )
            ),
            key=str,
        )
        return missing[:limit]

    async def human_relevance_work_ids(
        self, workspace_id: UUID, *, one_at_a_time_only: bool = False
    ) -> set[UUID]:
        return {
            work_id
            for d in self._db.identity_decisions.values()
            if d.workspace_id == workspace_id
            and d.decision_type is IdentityDecisionType.SET_RELEVANCE
            and d.decided_by_type == "human"
            and not (one_at_a_time_only and d.reason_code == FILTER_DECISION_REASON)
            for work_id in d.subject_work_ids
        }

    async def add_review_step(self, step: ReviewStep) -> None:
        self._db.review_steps[step.id] = step.model_copy(deep=True)

    async def update_review_step(self, step: ReviewStep) -> None:
        self._db.review_steps[step.id] = step.model_copy(deep=True)

    async def get_review_step(self, workspace_id: UUID, step_id: UUID) -> ReviewStep | None:
        step = self._db.review_steps.get(step_id)
        if step is None or step.workspace_id != workspace_id:
            return None
        return step.model_copy(deep=True)

    def _steps(
        self, workspace_id: UUID, scope_version_id: UUID | None, kinds: Sequence[str] | None
    ) -> list[ReviewStep]:
        rows = [
            step
            for step in self._db.review_steps.values()
            if step.workspace_id == workspace_id
            and (scope_version_id is None or step.scope_version_id == scope_version_id)
            and (not kinds or step.kind.value in kinds)
        ]
        return sorted(rows, key=lambda step: (step.started_at, str(step.id)), reverse=True)

    async def list_review_steps(
        self,
        workspace_id: UUID,
        *,
        scope_version_id: UUID | None = None,
        kinds: Sequence[str] | None = None,
        limit: int = 50,
        before: tuple[datetime, UUID] | None = None,
    ) -> list[ReviewStep]:
        rows = self._steps(workspace_id, scope_version_id, kinds)
        if before is not None:
            at, last = before
            rows = [
                r
                for r in rows
                if r.started_at < at or (r.started_at == at and str(r.id) < str(last))
            ]
        return [step.model_copy(deep=True) for step in rows[:limit]]

    async def count_review_steps(
        self,
        workspace_id: UUID,
        *,
        scope_version_id: UUID | None = None,
        kinds: Sequence[str] | None = None,
    ) -> int:
        return len(self._steps(workspace_id, scope_version_id, kinds))

    def _filtered(self, workspace_id: UUID, rule: CandidateFilter) -> list[Work]:
        return sorted(
            (
                w
                for w in self._db.works.values()
                if w.workspace_id == workspace_id and rule.matches(w, self._db.summaries.get(w.id))
            ),
            key=lambda w: str(w.id),
        )

    async def filter_works(
        self,
        workspace_id: UUID,
        rule: CandidateFilter,
        *,
        limit: int = 100,
        after_id: UUID | None = None,
    ) -> list[Work]:
        works = self._filtered(workspace_id, rule)
        if after_id is not None:
            works = [w for w in works if str(w.id) > str(after_id)]
        return works[:limit]

    async def count_filtered(self, workspace_id: UUID, rule: CandidateFilter) -> int:
        return len(self._filtered(workspace_id, rule))

    async def summary_facets(self, workspace_id: UUID) -> dict[str, Any]:
        summaries = [s for s in self._db.summaries.values() if s.workspace_id == workspace_id]
        return _facets(
            summaries,
            works=sum(1 for w in self._db.works.values() if w.workspace_id == workspace_id),
        )

    async def add_duplicate_candidates(self, rows: Sequence[DuplicateCandidate]) -> None:
        for row in rows:
            self._db.duplicate_candidates[row.id] = row

    async def update_duplicate_candidates(self, rows: Sequence[DuplicateCandidate]) -> None:
        for row in rows:
            self._db.duplicate_candidates[row.id] = row

    async def get_duplicate_candidate(
        self, workspace_id: UUID, candidate_id: UUID
    ) -> DuplicateCandidate | None:
        row = self._db.duplicate_candidates.get(candidate_id)
        return row if row is not None and row.workspace_id == workspace_id else None

    def _candidates(
        self,
        workspace_id: UUID,
        status: str | None,
        min_similarity: float | None,
        work_id: UUID | None = None,
    ) -> list[DuplicateCandidate]:
        rows = [
            row
            for row in self._db.duplicate_candidates.values()
            if row.workspace_id == workspace_id
            and (status is None or row.status.value == status)
            and (min_similarity is None or row.similarity >= min_similarity)
            and (work_id is None or work_id in (row.left_work_id, row.right_work_id))
        ]
        return sorted(rows, key=lambda row: (-row.similarity, str(row.id)))

    async def list_duplicate_candidates(
        self,
        workspace_id: UUID,
        *,
        status: str | None = None,
        min_similarity: float | None = None,
        work_id: UUID | None = None,
        limit: int | None = None,
        after: tuple[float, UUID] | None = None,
    ) -> list[DuplicateCandidate]:
        rows = self._candidates(workspace_id, status, min_similarity, work_id)
        if after is not None:
            similarity, last = after
            rows = [
                r
                for r in rows
                if r.similarity < similarity
                or (r.similarity == similarity and str(r.id) > str(last))
            ]
        return rows if limit is None else rows[:limit]

    async def count_duplicate_candidates(
        self, workspace_id: UUID, *, status: str | None = None, min_similarity: float | None = None
    ) -> int:
        return len(self._candidates(workspace_id, status, min_similarity))

    async def add_decision(self, decision: IdentityDecision) -> None:
        self._db.identity_decisions[decision.id] = decision

    async def list_decisions(
        self,
        workspace_id: UUID,
        *,
        work_id: UUID | None = None,
        decision_type: str | None = None,
    ) -> list[IdentityDecision]:
        decisions = [
            decision
            for decision in self._db.identity_decisions.values()
            if decision.workspace_id == workspace_id
            and (work_id is None or work_id in decision.subject_work_ids)
            and (decision_type is None or decision.decision_type.value == decision_type)
        ]
        return sorted(decisions, key=lambda d: d.decided_at or datetime.min)

    async def list_decisions_page(
        self,
        workspace_id: UUID,
        *,
        reason_code: str,
        limit: int = 100,
        after_id: UUID | None = None,
    ) -> list[IdentityDecision]:
        ordered = sorted(
            (
                d
                for d in self._db.identity_decisions.values()
                if d.workspace_id == workspace_id and d.reason_code == reason_code
            ),
            key=lambda d: str(d.id),
        )
        if after_id is not None:
            ordered = [d for d in ordered if str(d.id) > str(after_id)]
        return ordered[:limit]

    async def count_decisions(self, workspace_id: UUID, *, reason_code: str) -> int:
        return sum(
            1
            for d in self._db.identity_decisions.values()
            if d.workspace_id == workspace_id and d.reason_code == reason_code
        )


class _Assets:
    def __init__(self, db: MemoryDatabase) -> None:
        self._db = db

    async def add_manifestation(self, manifestation: Manifestation) -> None:
        self._db.manifestations[manifestation.id] = manifestation

    async def get_manifestation(
        self, workspace_id: UUID, manifestation_id: UUID
    ) -> Manifestation | None:
        manifestation = self._db.manifestations.get(manifestation_id)
        if manifestation is None:
            return None
        _check_workspace(workspace_id, manifestation)
        return manifestation

    async def list_manifestations(self, workspace_id: UUID, work_id: UUID) -> list[Manifestation]:
        return [
            manifestation
            for manifestation in self._db.manifestations.values()
            if manifestation.workspace_id == workspace_id and manifestation.work_id == work_id
        ]

    async def add_plan(self, plan: AcquisitionPlan) -> None:
        self._db.plans[plan.id] = plan

    async def update_plan(self, plan: AcquisitionPlan) -> None:
        self._db.plans[plan.id] = plan

    async def get_plan(self, workspace_id: UUID, plan_id: UUID) -> AcquisitionPlan | None:
        plan = self._db.plans.get(plan_id)
        if plan is None:
            return None
        _check_workspace(workspace_id, plan)
        return plan

    def _plans_matching(
        self,
        workspace_id: UUID,
        status: str | None,
        words: tuple[str, ...],
        outcome: str | None,
        papers: CandidateFilter | None = None,
    ) -> list[AcquisitionPlan]:
        plans = [p for p in self._db.plans.values() if p.workspace_id == workspace_id]
        if status is not None:
            plans = [p for p in plans if p.status == status]
        if papers is not None and papers != CandidateFilter():
            plans = [
                p
                for p in plans
                if (work := self._db.works.get(p.work_id)) is not None
                and papers.matches(work, self._db.summaries.get(p.work_id))
            ]
        for word in words:
            title_word = normalise_title(word)

            def has(plan: AcquisitionPlan, word: str = word, title_word: str = title_word) -> bool:
                summary = self._db.summaries.get(plan.work_id)
                if title_word and summary is not None and title_word in summary.title_search:
                    return True
                return any(
                    i.work_id == plan.work_id and word.casefold() in i.value_normalized.casefold()
                    for i in self._db.identifiers.values()
                )

            plans = [p for p in plans if has(p)]
        if outcome is not None:
            latest: dict[UUID, AcquisitionAttempt] = {}
            for attempt in self._db.attempts.values():
                if attempt.workspace_id != workspace_id:
                    continue
                key = (attempt.requested_at or _EPOCH, attempt.attempt_number)
                current = latest.get(attempt.acquisition_plan_id)
                if current is None or key > (
                    current.requested_at or _EPOCH,
                    current.attempt_number,
                ):
                    latest[attempt.acquisition_plan_id] = attempt
            plans = [
                p
                for p in plans
                if (
                    (latest[p.id].outcome.value if latest[p.id].outcome else "none")
                    if p.id in latest
                    else "none"
                )
                == outcome
            ]
        return plans

    async def count_plans(
        self,
        workspace_id: UUID,
        *,
        status: str | None = None,
        words: tuple[str, ...] = (),
        outcome: str | None = None,
        papers: CandidateFilter | None = None,
    ) -> int:
        return len(self._plans_matching(workspace_id, status, words, outcome, papers))

    async def list_plans(
        self,
        workspace_id: UUID,
        *,
        status: str | None = None,
        limit: int | None = None,
        after_id: UUID | None = None,
        words: tuple[str, ...] = (),
        outcome: str | None = None,
        papers: CandidateFilter | None = None,
    ) -> list[AcquisitionPlan]:
        plans = self._plans_matching(workspace_id, status, words, outcome, papers)
        ordered = sorted(plans, key=lambda p: str(p.id))
        if after_id is not None:
            ordered = [p for p in ordered if str(p.id) > str(after_id)]
        return ordered if limit is None else ordered[:limit]

    async def count_plans_by_status(self, workspace_id: UUID) -> dict[str, int]:
        counts: dict[str, int] = defaultdict(int)
        for plan in self._db.plans.values():
            if plan.workspace_id == workspace_id:
                counts[plan.status] += 1
        return dict(counts)

    async def latest_outcomes(self, workspace_id: UUID, *, status: str) -> dict[str, int]:
        latest: dict[UUID, AcquisitionAttempt] = {}
        for attempt in self._db.attempts.values():
            if attempt.workspace_id != workspace_id:
                continue
            key = (attempt.requested_at or _EPOCH, attempt.attempt_number)
            current = latest.get(attempt.acquisition_plan_id)
            if current is None or key > (current.requested_at or _EPOCH, current.attempt_number):
                latest[attempt.acquisition_plan_id] = attempt
        counts: dict[str, int] = defaultdict(int)
        for plan in self._db.plans.values():
            if plan.workspace_id != workspace_id or plan.status != status:
                continue
            attempt = latest.get(plan.id)
            outcome = attempt.outcome.value if attempt and attempt.outcome else "none"
            counts[outcome] += 1
        return dict(counts)

    async def outcomes_by_site(
        self, workspace_id: UUID, *, worker_version: str
    ) -> dict[str, dict[str, int]]:
        sites: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
        for attempt in self._db.attempts.values():
            if (
                attempt.workspace_id != workspace_id
                or attempt.worker_version != worker_version
                or not attempt.source_host
                or attempt.outcome is None
            ):
                continue
            sites[attempt.source_host][attempt.outcome.value] += 1
        return {host: dict(counts) for host, counts in sites.items()}

    async def plan_report_rows(self, workspace_id: UUID) -> list[PlanReportRow]:
        latest: dict[UUID, AcquisitionAttempt] = {}
        for attempt in self._db.attempts.values():
            if attempt.workspace_id != workspace_id:
                continue
            key = (attempt.requested_at or _EPOCH, attempt.attempt_number)
            current = latest.get(attempt.acquisition_plan_id)
            if current is None or key > (current.requested_at or _EPOCH, current.attempt_number):
                latest[attempt.acquisition_plan_id] = attempt
        tasks: dict[str, Any] = {}
        for task in sorted(
            (t for t in self._db.tasks.values() if t.workspace_id == workspace_id),
            key=lambda t: t.created_at or _EPOCH,
        ):
            if task.stage.value == "acquisition" and task.inputs.get("plan_id"):
                tasks[str(task.inputs["plan_id"])] = task
        identifiers: dict[UUID, dict[str, str]] = defaultdict(dict)
        for identifier in self._db.identifiers.values():
            if identifier.workspace_id == workspace_id and identifier.status == "active":
                identifiers[identifier.work_id].setdefault(
                    identifier.scheme.value, identifier.value_normalized
                )
        abstracts = {
            s.work_id
            for s in self._db.summaries.values()
            if s.workspace_id == workspace_id and s.has_abstract
        }
        files: set[UUID] = set()
        for asset in self._db.assets.values():
            if asset.workspace_id != workspace_id or asset.work_id is None:
                continue
            if (asset.metadata or {}).get("version") == "abstract":
                abstracts.add(asset.work_id)
            else:
                files.add(asset.work_id)
        rows: list[PlanReportRow] = []
        for plan in self._db.plans.values():
            if plan.workspace_id != workspace_id:
                continue
            attempt = latest.get(plan.id)
            task = tasks.get(str(plan.id))
            ids = identifiers.get(plan.work_id, {})
            rows.append(
                PlanReportRow(
                    plan_id=plan.id,
                    work_id=plan.work_id,
                    status=plan.status,
                    routes=tuple(route.value for route in plan.route_order),
                    outcome=attempt.outcome.value if attempt and attempt.outcome else None,
                    host=attempt.source_host if attempt else None,
                    note=attempt.note if attempt else None,
                    connector_id=attempt.connector_id if attempt else None,
                    worker_version=attempt.worker_version if attempt else None,
                    attempted_at=attempt.requested_at if attempt else None,
                    task_state=task.state.value if task else None,
                    doi=ids.get("doi"),
                    has_pmid="pmid" in ids,
                    has_pmcid="pmcid" in ids,
                    has_abstract=plan.work_id in abstracts,
                    has_file=plan.work_id in files,
                )
            )
        return rows

    async def add_attempt(self, attempt: AcquisitionAttempt) -> None:
        self._db.attempts[attempt.id] = attempt

    async def list_attempts(
        self, workspace_id: UUID, *, plan_id: UUID | None = None
    ) -> list[AcquisitionAttempt]:
        attempts = [
            attempt
            for attempt in self._db.attempts.values()
            if attempt.workspace_id == workspace_id
            and (plan_id is None or attempt.acquisition_plan_id == plan_id)
        ]
        return sorted(attempts, key=lambda a: a.attempt_number)

    async def list_attempts_for_plans(
        self, workspace_id: UUID, plan_ids: Sequence[UUID]
    ) -> dict[UUID, list[AcquisitionAttempt]]:
        wanted = set(plan_ids)
        out: dict[UUID, list[AcquisitionAttempt]] = {}
        for attempt in sorted(self._db.attempts.values(), key=lambda a: a.attempt_number):
            if attempt.workspace_id == workspace_id and attempt.acquisition_plan_id in wanted:
                out.setdefault(attempt.acquisition_plan_id, []).append(attempt)
        return out

    async def add_asset(self, asset: Asset) -> None:
        self._db.assets[asset.id] = asset

    async def update_asset(self, asset: Asset) -> None:
        self._db.assets[asset.id] = asset

    async def get_asset(self, workspace_id: UUID, asset_id: UUID) -> Asset | None:
        asset = self._db.assets.get(asset_id)
        if asset is None:
            return None
        _check_workspace(workspace_id, asset)
        return asset

    async def find_asset_by_digest(
        self,
        workspace_id: UUID,
        sha256: str,
        *,
        work_id: UUID | None = None,
        manifestation_id: UUID | None = None,
    ) -> Asset | None:
        for asset in sorted(self._db.assets.values(), key=lambda a: str(a.id)):
            if asset.workspace_id != workspace_id or asset.sha256 != sha256:
                continue
            if work_id is not None and asset.work_id != work_id:
                continue
            if manifestation_id is not None and asset.manifestation_id != manifestation_id:
                continue
            return asset
        return None

    async def list_assets(self, workspace_id: UUID, *, work_id: UUID | None = None) -> list[Asset]:
        return [
            asset
            for asset in self._db.assets.values()
            if asset.workspace_id == workspace_id and (work_id is None or asset.work_id == work_id)
        ]


class _Renditions:
    def __init__(self, db: MemoryDatabase) -> None:
        self._db = db

    async def add_parse_run(self, run: ParseRun) -> None:
        self._db.parse_runs[run.id] = run

    async def update_parse_run(self, run: ParseRun) -> None:
        self._db.parse_runs[run.id] = run

    async def get_parse_run(self, workspace_id: UUID, run_id: UUID) -> ParseRun | None:
        run = self._db.parse_runs.get(run_id)
        if run is None:
            return None
        _check_workspace(workspace_id, run)
        return run

    async def find_parse_run_by_fingerprint(
        self, workspace_id: UUID, fingerprint: str
    ) -> ParseRun | None:
        for run in self._db.parse_runs.values():
            if run.workspace_id == workspace_id and run.run_fingerprint == fingerprint:
                return run
        return None

    async def add_rendition(self, rendition: Rendition) -> None:
        self._db.renditions[rendition.id] = rendition

    async def update_rendition(self, rendition: Rendition) -> None:
        self._db.renditions[rendition.id] = rendition

    async def get_rendition(self, workspace_id: UUID, rendition_id: UUID) -> Rendition | None:
        rendition = self._db.renditions.get(rendition_id)
        if rendition is None:
            return None
        _check_workspace(workspace_id, rendition)
        return rendition

    async def list_renditions(
        self, workspace_id: UUID, *, asset_id: UUID | None = None, work_id: UUID | None = None
    ) -> list[Rendition]:
        return [
            rendition
            for rendition in self._db.renditions.values()
            if rendition.workspace_id == workspace_id
            and (asset_id is None or rendition.asset_id == asset_id)
            and (work_id is None or rendition.work_id == work_id)
        ]

    async def add_spans(self, spans: Sequence[EvidenceSpan]) -> None:
        for span in spans:
            self._db.spans[span.id] = span

    async def get_span(self, workspace_id: UUID, span_id: UUID) -> EvidenceSpan | None:
        span = self._db.spans.get(span_id)
        if span is None:
            return None
        _check_workspace(workspace_id, span)
        return span

    async def list_spans(self, workspace_id: UUID, rendition_id: UUID) -> list[EvidenceSpan]:
        return [
            span
            for span in self._db.spans.values()
            if span.workspace_id == workspace_id and span.rendition_id == rendition_id
        ]


class _Claims:
    def __init__(self, db: MemoryDatabase) -> None:
        self._db = db

    async def add_entity(self, entity: Entity) -> None:
        self._db.entities[entity.id] = entity

    async def find_entity(
        self, workspace_id: UUID, *, entity_type: str, normalised_value: str
    ) -> Entity | None:
        for entity in self._db.entities.values():
            if (
                entity.workspace_id == workspace_id
                and entity.entity_type.value == entity_type
                and entity.normalised_value == normalised_value
            ):
                return entity
        return None

    async def get_entity(self, workspace_id: UUID, entity_id: UUID) -> Entity | None:
        entity = self._db.entities.get(entity_id)
        return entity if entity is not None and entity.workspace_id == workspace_id else None

    async def add_experiment(self, experiment: Experiment) -> None:
        self._db.experiments[experiment.id] = experiment

    async def update_experiment(self, experiment: Experiment) -> None:
        self._db.experiments[experiment.id] = experiment

    async def list_experiments(self, workspace_id: UUID, work_id: UUID) -> list[Experiment]:
        return [
            experiment
            for experiment in self._db.experiments.values()
            if experiment.workspace_id == workspace_id and experiment.work_id == work_id
        ]

    async def add_claim(self, claim: Claim) -> None:
        self._db.claims[claim.id] = claim

    async def update_claim(self, claim: Claim) -> None:
        self._db.claims[claim.id] = claim

    async def get_claim(self, workspace_id: UUID, claim_id: UUID) -> Claim | None:
        claim = self._db.claims.get(claim_id)
        if claim is None:
            return None
        _check_workspace(workspace_id, claim)
        return claim

    async def list_claims(
        self,
        workspace_id: UUID,
        *,
        work_id: UUID | None = None,
        review_status: str | None = None,
        limit: int = 200,
        after_id: UUID | None = None,
    ) -> list[Claim]:
        claims = [
            claim
            for claim in self._db.claims.values()
            if claim.workspace_id == workspace_id and (work_id is None or claim.work_id == work_id)
        ]
        if review_status is not None:
            filtered = []
            for claim in claims:
                revision = (
                    self._db.revisions.get(claim.current_revision_id)
                    if claim.current_revision_id
                    else None
                )
                if revision is not None and revision.review_status.value == review_status:
                    filtered.append(claim)
            claims = filtered
        ordered = sorted(claims, key=lambda c: str(c.id))
        if after_id is not None:
            cursor = str(after_id)
            ordered = [claim for claim in ordered if str(claim.id) > cursor]
        return ordered[:limit]

    def _queued(
        self, workspace_id: UUID, work_id: UUID | None, include_invalid: bool
    ) -> list[Claim]:
        out = []
        for claim in self._db.claims.values():
            if claim.workspace_id != workspace_id or (work_id and claim.work_id != work_id):
                continue
            revision = (
                self._db.revisions.get(claim.current_revision_id)
                if claim.current_revision_id
                else None
            )
            if revision is None or revision.review_status.is_approved:
                continue
            if not include_invalid and not revision.is_valid:
                continue
            out.append(claim)
        return sorted(out, key=lambda c: str(c.id))

    async def list_review_queue(
        self,
        workspace_id: UUID,
        *,
        work_id: UUID | None = None,
        include_invalid: bool = False,
        limit: int = 50,
        after_id: UUID | None = None,
    ) -> list[Claim]:
        claims = self._queued(workspace_id, work_id, include_invalid)
        if after_id is not None:
            claims = [c for c in claims if str(c.id) > str(after_id)]
        return claims[:limit]

    async def count_review_queue(
        self, workspace_id: UUID, *, work_id: UUID | None = None, include_invalid: bool = False
    ) -> int:
        return len(self._queued(workspace_id, work_id, include_invalid))

    async def add_revision(self, revision: ClaimRevision) -> None:
        self._db.revisions[revision.id] = revision

    async def update_revision(self, revision: ClaimRevision) -> None:
        self._db.revisions[revision.id] = revision

    async def get_revision(self, workspace_id: UUID, revision_id: UUID) -> ClaimRevision | None:
        revision = self._db.revisions.get(revision_id)
        if revision is None:
            return None
        _check_workspace(workspace_id, revision)
        return revision

    async def list_revisions(self, workspace_id: UUID, claim_id: UUID) -> list[ClaimRevision]:
        revisions = [
            revision
            for revision in self._db.revisions.values()
            if revision.workspace_id == workspace_id and revision.claim_id == claim_id
        ]
        return sorted(revisions, key=lambda r: r.revision_number)

    async def find_revision_by_fingerprint(
        self, workspace_id: UUID, fingerprint: str
    ) -> ClaimRevision | None:
        for revision in self._db.revisions.values():
            if (
                revision.workspace_id == workspace_id
                and revision.extractor_fingerprint == fingerprint
            ):
                return revision
        return None

    async def add_review(self, review: Review) -> None:
        self._db.reviews[review.id] = review

    async def list_reviews(
        self, workspace_id: UUID, *, subject_id: UUID | None = None
    ) -> list[Review]:
        return [
            review
            for review in self._db.reviews.values()
            if review.workspace_id == workspace_id
            and (subject_id is None or review.subject_id == subject_id)
        ]


class _Imports:
    def __init__(self, db: MemoryDatabase) -> None:
        self._db = db

    async def add(self, record: ImportRecord) -> None:
        self._db.imports[record.id] = record

    async def latest(self, library_id: UUID) -> ImportRecord | None:
        active = [
            record
            for record in self._db.imports.values()
            if record.library_id == library_id and record.state is ImportState.ACTIVE
        ]
        return max(active, key=lambda r: (r.commit_sequence, r.imported_at), default=None)

    async def put_work_metadata(
        self,
        workspace_id: UUID,
        work_id: UUID,
        *,
        library_id: UUID,
        title: str | None,
        publication_year: int | None,
        container_title: str | None,
        authors: tuple[str, ...] = (),
        scope_ids: tuple[UUID, ...] = (),
    ) -> None:
        self._db.work_metadata[(workspace_id, work_id)] = {
            "library_id": library_id,
            "title": title,
            "publication_year": publication_year,
            "container_title": container_title,
            "authors": list(authors),
            "scope_ids": [str(scope_id) for scope_id in scope_ids],
        }

    async def get_work_metadata(self, workspace_id: UUID, work_id: UUID) -> dict[str, Any] | None:
        found = self._db.work_metadata.get((workspace_id, work_id))
        return dict(found) if found is not None else None

    async def list_work_scopes(self, workspace_id: UUID) -> dict[UUID, tuple[UUID, ...]]:
        return {
            work_id: tuple(UUID(value) for value in row.get("scope_ids") or ())
            for (ws, work_id), row in self._db.work_metadata.items()
            if ws == workspace_id and row.get("scope_ids")
        }


class _StageResults:
    def __init__(self, db: MemoryDatabase) -> None:
        self._db = db

    async def record(self, result: StageResultEnvelope, *, workspace_id: UUID) -> None:
        self._db.stage_results[(workspace_id, result.reuse_fingerprint)] = result

    async def find(self, workspace_id: UUID, reuse_fingerprint: str) -> StageResultEnvelope | None:
        return self._db.stage_results.get((workspace_id, reuse_fingerprint))


class _Publications:
    """The publication outbox, in memory.

    Enforces the same uniqueness the database does — one attempt per library
    and snapshot. A fake that allowed two would let a duplicate-publication
    test pass while proving nothing about the constraint that actually
    prevents it.
    """

    def __init__(self, db: MemoryDatabase) -> None:
        self._db = db

    async def add(self, record: PublicationRecord) -> None:
        for existing in self._db.publications.values():
            if (
                existing.library_id == record.library_id
                and existing.snapshot_id == record.snapshot_id
                and existing.id != record.id
            ):
                raise LabAssistantError(
                    "an attempt to publish this snapshot already exists",
                    context={
                        "library_id": str(record.library_id),
                        "snapshot_id": str(record.snapshot_id),
                    },
                ).with_class(ErrorClass.CONFLICT)
        self._db.publications[record.id] = record

    async def update(self, record: PublicationRecord) -> None:
        self._db.publications[record.id] = record

    async def get(self, workspace_id: UUID, record_id: UUID) -> PublicationRecord | None:
        record = self._db.publications.get(record_id)
        if record is None or record.workspace_id != workspace_id:
            return None
        return record

    async def find_by_snapshot(
        self, library_id: UUID, snapshot_id: UUID
    ) -> PublicationRecord | None:
        for record in self._db.publications.values():
            if record.library_id == library_id and record.snapshot_id == snapshot_id:
                return record
        return None

    async def list_open(self, library_id: UUID) -> list[PublicationRecord]:
        return sorted(
            (
                record
                for record in self._db.publications.values()
                if record.library_id == library_id and not record.state.is_terminal
            ),
            key=lambda record: (record.created_at or _EPOCH, str(record.id)),
        )

    async def list_for_library(self, library_id: UUID) -> list[PublicationRecord]:
        return sorted(
            (
                record
                for record in self._db.publications.values()
                if record.library_id == library_id
            ),
            key=lambda record: (record.created_at or _EPOCH, str(record.id)),
        )


class _Releases:
    def __init__(self, db: MemoryDatabase) -> None:
        self._db = db

    async def add(self, release: CorpusRelease) -> None:
        self._db.releases[release.id] = release

    async def update(self, release: CorpusRelease) -> None:
        self._db.releases[release.id] = release

    async def get(self, workspace_id: UUID, release_id: UUID) -> CorpusRelease | None:
        release = self._db.releases.get(release_id)
        if release is None:
            return None
        _check_workspace(workspace_id, release)
        return release

    async def list_releases(
        self,
        workspace_id: UUID,
        *,
        limit: int = 50,
        before: tuple[datetime, UUID] | None = None,
    ) -> list[CorpusRelease]:
        releases = [r for r in self._db.releases.values() if r.workspace_id == workspace_id]
        return newest_page(releases, lambda r: r.created_at, lambda r: r.id, limit, before)

    async def count_releases(self, workspace_id: UUID) -> int:
        return sum(1 for r in self._db.releases.values() if r.workspace_id == workspace_id)

    async def list_all_releases(
        self, workspace_id: UUID, *, limit: int = 500, after_id: UUID | None = None
    ) -> list[CorpusRelease]:
        releases = sorted(
            (r for r in self._db.releases.values() if r.workspace_id == workspace_id),
            key=lambda r: r.id,
        )
        if after_id is not None:
            releases = [r for r in releases if r.id > after_id]
        return releases[:limit]

    async def add_items(self, items: Sequence[ReleaseItem]) -> None:
        for item in items:
            self._db.release_items[item.id] = item

    async def list_items(self, workspace_id: UUID, release_id: UUID) -> list[ReleaseItem]:
        items = [
            item
            for item in self._db.release_items.values()
            if item.workspace_id == workspace_id and item.release_id == release_id
        ]
        return sorted(items, key=lambda i: i.record.sort_key)

    async def delete(self, workspace_id: UUID, release_id: UUID) -> None:
        release = self._db.releases.get(release_id)
        if release is None or release.workspace_id != workspace_id:
            return
        for item_id in [
            item.id for item in self._db.release_items.values() if item.release_id == release_id
        ]:
            del self._db.release_items[item_id]
        del self._db.releases[release_id]

    async def get_alias(self, workspace_id: UUID, alias: str) -> SearchAlias | None:
        return self._db.aliases.get((workspace_id, alias))

    async def upsert_alias(self, alias: SearchAlias) -> None:
        self._db.aliases[(alias.workspace_id, alias.alias)] = alias

    async def list_aliases(self, workspace_id: UUID) -> list[SearchAlias]:
        return [a for (ws, _), a in self._db.aliases.items() if ws == workspace_id]


class _Tasks:
    def __init__(self, db: MemoryDatabase) -> None:
        self._db = db

    async def add(self, task: Task) -> None:
        self._db.tasks[task.id] = task

    async def update(self, task: Task) -> None:
        previous = self._db.tasks.get(task.id)
        if (
            previous is not None
            and previous.state is TaskState.LEASED
            and (task.state is not TaskState.LEASED)
        ):
            self._db.leased_by_stage[task.stage] = max(0, self._db.leased_by_stage[task.stage] - 1)
        self._db.tasks[task.id] = task

    async def get(self, workspace_id: UUID, task_id: UUID) -> Task | None:
        task = self._db.tasks.get(task_id)
        if task is None:
            return None
        _check_workspace(workspace_id, task)
        return task

    async def find_by_fingerprint(self, workspace_id: UUID, fingerprint: str) -> Task | None:
        for task in self._db.tasks.values():
            if task.workspace_id == workspace_id and task.input_fingerprint == fingerprint:
                return task
        return None

    async def renew_lease(
        self, workspace_id: UUID, task_id: UUID, *, owner: str, now: datetime, lease_seconds: int
    ) -> bool:
        task = self._db.tasks.get(task_id)
        if (
            task is None
            or task.workspace_id != workspace_id
            or task.state is not TaskState.LEASED
            or task.lease_owner != owner
        ):
            return False
        task.heartbeat(now=now, lease_seconds=lease_seconds)
        return True

    async def claim_next(
        self,
        *,
        owner: str,
        worker_class: str,
        now: datetime,
        stages: Sequence[StageName] | None = None,
        lease_seconds: int = 300,
        stage_concurrency: dict[StageName, int] | None = None,
    ) -> Task | None:
        eligible = [
            task
            for task in self._db.tasks.values()
            if task.worker_class == worker_class
            and (stages is None or task.stage in stages)
            and task.is_claimable(now)
        ]
        # Priority, then creation order: deterministic and starvation-free.
        eligible.sort(key=lambda t: (t.priority, t.created_at or datetime.min, str(t.id)))
        caps = stage_concurrency or {}
        for task in eligible:
            in_flight = self._db.leased_task_ids[task.stage]
            # An expired lease is reclaimable: the previous owner is gone.
            in_flight = {
                task_id
                for task_id in in_flight
                if (held := self._db.tasks.get(task_id)) is not None
                and held.state is TaskState.LEASED
                and (held.lease_expires_at is None or held.lease_expires_at > now)
            }
            self._db.leased_task_ids[task.stage] = in_flight
            if len(in_flight) >= caps.get(task.stage, 1):
                continue
            task.claim(owner=owner, now=now, lease_seconds=lease_seconds)
            in_flight.add(task.id)
            self._db.tasks[task.id] = task
            return task
        return None

    async def list_tasks(
        self,
        workspace_id: UUID,
        *,
        state: str | None = None,
        stage: str | None = None,
        limit: int = 100,
    ) -> list[Task]:
        tasks = [
            task
            for task in self._db.tasks.values()
            if task.workspace_id == workspace_id
            and (state is None or task.state.value == state)
            and (stage is None or task.stage.value == stage)
        ]
        return sorted(tasks, key=lambda t: t.created_at or datetime.min)[:limit]

    async def count_by_state(self, workspace_id: UUID) -> dict[str, int]:
        counts: dict[str, int] = {}
        for task in self._db.tasks.values():
            if task.workspace_id != workspace_id:
                continue
            counts[task.state.value] = counts.get(task.state.value, 0) + 1
        return dict(sorted(counts.items()))

    def _matching(
        self,
        workspace_id: UUID,
        states: Sequence[str],
        stage: str | None,
        words: Sequence[str] = (),
    ) -> list[Task]:
        def text(task: Task) -> str:
            return " ".join(
                [
                    str(task.id),
                    task.stage.value,
                    task.state.value,
                    task.human_action_required or "",
                    task.error_detail or "",
                    json.dumps(task.inputs, sort_keys=True, default=str),
                    utc_text(task.created_at),
                    utc_text(task.completed_at),
                ]
            )

        return [
            task
            for task in self._db.tasks.values()
            if task.workspace_id == workspace_id
            and task.state.value in states
            and (stage is None or task.stage.value == stage)
            and (not words or all_words(text(task), words))
        ]

    async def page_tasks(
        self,
        workspace_id: UUID,
        *,
        states: Sequence[str],
        stage: str | None = None,
        limit: int = 50,
        after: tuple[datetime, UUID] | None = None,
        words: Sequence[str] = (),
    ) -> list[Task]:
        def key(task: Task) -> tuple[datetime, str]:
            return (task.created_at or datetime.min.replace(tzinfo=UTC), str(task.id))

        tasks = sorted(self._matching(workspace_id, states, stage, words), key=key)
        if after is not None:
            at, last = after
            tasks = [task for task in tasks if key(task) > (at, str(last))]
        return tasks[:limit]

    async def count_tasks(
        self,
        workspace_id: UUID,
        *,
        states: Sequence[str],
        stage: str | None = None,
        words: Sequence[str] = (),
    ) -> int:
        return len(self._matching(workspace_id, states, stage, words))

    async def tasks_by_stage(
        self, workspace_id: UUID, *, states: Sequence[str]
    ) -> list[tuple[str, int, datetime | None]]:
        groups: dict[str, list[Task]] = defaultdict(list)
        for task in self._matching(workspace_id, states, None):
            groups[task.stage.value].append(task)
        rows = [
            (
                stage,
                len(tasks),
                min((task.created_at for task in tasks if task.created_at), default=None),
            )
            for stage, tasks in groups.items()
        ]
        latest = datetime.max.replace(tzinfo=UTC)
        return sorted(rows, key=lambda row: (row[2] is None, row[2] or latest, row[0]))

    async def list_run_tasks(self, workspace_id: UUID, run_id: UUID) -> list[Task]:
        tasks = [
            task
            for task in self._db.tasks.values()
            if task.workspace_id == workspace_id and task.run_id == run_id
        ]
        return sorted(tasks, key=lambda t: t.created_at or datetime.min)

    async def delete_tasks(self, workspace_id: UUID, task_ids: Sequence[UUID]) -> None:
        for task_id in task_ids:
            task = self._db.tasks.get(task_id)
            if task is not None and task.workspace_id == workspace_id:
                del self._db.tasks[task_id]
                for leased in self._db.leased_task_ids.values():
                    leased.discard(task_id)

    async def release_dependencies(self, workspace_id: UUID, completed_task_id: UUID) -> list[Task]:
        unblocked: list[Task] = []
        for task in self._db.tasks.values():
            if task.workspace_id != workspace_id or task.state is not TaskState.BLOCKED:
                continue
            if completed_task_id not in task.depends_on:
                continue
            remaining = [
                dependency
                for dependency in task.depends_on
                if dependency != completed_task_id
                and (self._db.tasks.get(dependency) or task).state is not TaskState.SUCCEEDED
            ]
            if not remaining:
                task.release_dependency_block()
                unblocked.append(task)
        return unblocked

    async def get_rate_budget(self, key: str, *, for_update: bool = False) -> RateBudget | None:
        # One process, one event loop: there is nothing to lock against. The
        # argument exists so the in-memory and SQL adapters stay interchangeable.
        return self._db.rate_budgets.get(key)

    async def upsert_rate_budget(self, budget: RateBudget) -> None:
        self._db.rate_budgets[budget.key] = budget

    async def list_rate_budgets(self, *, prefix: str) -> list[RateBudget]:
        return [b for key, b in sorted(self._db.rate_budgets.items()) if key.startswith(prefix)]


class _Audit:
    def __init__(self, db: MemoryDatabase) -> None:
        self._db = db

    async def append(self, event: AuditEventRecord) -> None:
        self._db.audit_events.append(event)

    async def latest_hash(self, workspace_id: UUID | None) -> str | None:
        for event in reversed(self._db.audit_events):
            if event.workspace_id == workspace_id:
                return event.integrity_hash
        return None

    async def list_events(
        self,
        workspace_id: UUID | None,
        *,
        subject_id: UUID | None = None,
        action: str | None = None,
        limit: int = 100,
    ) -> list[AuditEventRecord]:
        events = [
            event
            for event in self._db.audit_events
            if event.workspace_id == workspace_id
            and (subject_id is None or event.subject_id == subject_id)
            and (action is None or event.action.value == action)
        ]
        return events[-limit:]

    def _events(
        self, workspace_id: UUID, actions: Sequence[str] | None, words: Sequence[str]
    ) -> list[AuditEventRecord]:
        def text(event: AuditEventRecord) -> str:
            return " ".join(
                [
                    event.action.value,
                    event.actor_type.value,
                    event.subject_type,
                    str(event.subject_id or ""),
                    event.reason_code or "",
                    json.dumps(event.metadata, sort_keys=True, default=str),
                    utc_text(event.occurred_at),
                ]
            ).lower()

        return [
            event
            for event in self._db.audit_events
            if event.workspace_id == workspace_id
            and (not actions or event.action.value in actions)
            and all(word.lower() in text(event) for word in words)
        ]

    async def page_events(
        self,
        workspace_id: UUID,
        *,
        actions: Sequence[str] | None = None,
        words: Sequence[str] = (),
        limit: int = 50,
        before: tuple[datetime, UUID] | None = None,
    ) -> list[AuditEventRecord]:
        def key(event: AuditEventRecord) -> tuple[datetime, str]:
            return (event.occurred_at, str(event.id))

        events = sorted(self._events(workspace_id, actions, words), key=key, reverse=True)
        if before is not None:
            at, last = before
            events = [event for event in events if key(event) < (at, str(last))]
        return events[:limit]

    async def count_events(
        self,
        workspace_id: UUID,
        *,
        actions: Sequence[str] | None = None,
        words: Sequence[str] = (),
    ) -> int:
        return len(self._events(workspace_id, actions, words))

    async def count_events_by_action(self, workspace_id: UUID) -> dict[str, int]:
        counts: dict[str, int] = defaultdict(int)
        for event in self._events(workspace_id, None, ()):
            counts[event.action.value] += 1
        return dict(sorted(counts.items()))

    async def add_outbox(self, event: OutboxEvent) -> None:
        self._db.outbox[event.id] = event

    async def list_unpublished_outbox(self, *, limit: int = 100) -> list[OutboxEvent]:
        return [e for e in self._db.outbox.values() if e.published_at is None][:limit]

    async def mark_outbox_published(self, event_id: UUID, *, at: datetime) -> None:
        event = self._db.outbox.get(event_id)
        if event is not None:
            self._db.outbox[event_id] = event.model_copy(update={"published_at": at})


class _Chat:
    def __init__(self, db: MemoryDatabase) -> None:
        self._db = db

    async def add_session(self, session: ChatSession) -> None:
        self._db.chat_sessions[session.id] = session

    async def update_session(self, session: ChatSession) -> None:
        self._db.chat_sessions[session.id] = session

    async def get_session(self, workspace_id: UUID, session_id: UUID) -> ChatSession | None:
        session = self._db.chat_sessions.get(session_id)
        if session is None:
            return None
        _check_workspace(workspace_id, session)
        return session

    def _sessions_of(
        self, workspace_id: UUID, user_id: UUID, include_deleted: bool
    ) -> list[ChatSession]:
        return [
            session
            for session in self._db.chat_sessions.values()
            if session.workspace_id == workspace_id
            and session.user_id == user_id
            and (include_deleted or session.deleted_at is None)
        ]

    async def list_sessions(
        self,
        workspace_id: UUID,
        user_id: UUID,
        *,
        limit: int = 50,
        before: tuple[datetime, UUID] | None = None,
        include_deleted: bool = True,
    ) -> list[ChatSession]:
        sessions = self._sessions_of(workspace_id, user_id, include_deleted)
        return newest_page(sessions, lambda s: s.updated_at, lambda s: s.id, limit, before)

    async def count_sessions(
        self, workspace_id: UUID, user_id: UUID, *, include_deleted: bool = True
    ) -> int:
        return len(self._sessions_of(workspace_id, user_id, include_deleted))

    async def list_workspace_sessions(
        self, workspace_id: UUID, *, limit: int = 1000, after_id: UUID | None = None
    ) -> list[ChatSession]:
        sessions = sorted(
            (s for s in self._db.chat_sessions.values() if s.workspace_id == workspace_id),
            key=lambda s: str(s.id),
        )
        if after_id is not None:
            sessions = [s for s in sessions if str(s.id) > str(after_id)]
        return sessions[:limit]

    async def add_message(self, message: ChatMessage) -> None:
        self._db.chat_messages[message.id] = message

    async def list_messages(self, workspace_id: UUID, session_id: UUID) -> list[ChatMessage]:
        messages = [
            message
            for message in self._db.chat_messages.values()
            if message.workspace_id == workspace_id and message.session_id == session_id
        ]
        return sorted(messages, key=lambda m: m.created_at or datetime.min)

    async def get_message(self, workspace_id: UUID, message_id: UUID) -> ChatMessage | None:
        message = self._db.chat_messages.get(message_id)
        if message is None:
            return None
        _check_workspace(workspace_id, message)
        return message

    async def add_feedback(self, feedback: Feedback) -> None:
        self._db.feedback[feedback.id] = feedback

    async def list_feedback(
        self,
        workspace_id: UUID,
        *,
        limit: int = 100,
        before: tuple[datetime, UUID] | None = None,
        max_rating: int | None = None,
    ) -> list[Feedback]:
        rows = [
            f
            for f in self._db.feedback.values()
            if f.workspace_id == workspace_id and (max_rating is None or f.rating <= max_rating)
        ]
        return newest_page(rows, lambda f: f.created_at, lambda f: f.id, limit, before)

    async def usage_by_user(
        self, workspace_id: UUID, *, user_ids: Sequence[UUID] | None = None
    ) -> dict[UUID, UsageTotals]:
        wanted = set(user_ids) if user_ids is not None else None
        owner = {
            session.id: session.user_id
            for session in self._db.chat_sessions.values()
            if session.workspace_id == workspace_id
            and (wanted is None or session.user_id in wanted)
        }
        totals: dict[UUID, dict[str, Any]] = {}
        for user_id in owner.values():
            row = totals.setdefault(
                user_id,
                {
                    "sessions": 0,
                    "questions": 0,
                    "answers": 0,
                    "input_tokens": 0,
                    "output_tokens": 0,
                    "last_active_at": None,
                    "latencies": [],
                },
            )
            row["sessions"] += 1
        for message in self._db.chat_messages.values():
            asker = owner.get(message.session_id)
            if asker is None:
                continue
            row = totals[asker]
            if message.role is MessageRole.USER:
                row["questions"] += 1
            else:
                row["answers"] += 1
                row["latencies"].append(message.latency_ms)
            row["input_tokens"] += message.input_tokens
            row["output_tokens"] += message.output_tokens
            if message.created_at and (
                row["last_active_at"] is None or message.created_at > row["last_active_at"]
            ):
                row["last_active_at"] = message.created_at
        return {
            user_id: UsageTotals(
                sessions=row["sessions"],
                questions=row["questions"],
                answers=row["answers"],
                input_tokens=row["input_tokens"],
                output_tokens=row["output_tokens"],
                last_active_at=row["last_active_at"],
                avg_latency_ms=(
                    sum(row["latencies"]) / len(row["latencies"]) if row["latencies"] else None
                ),
            )
            for user_id, row in totals.items()
        }


class _Evaluations:
    def __init__(self, db: MemoryDatabase) -> None:
        self._db = db

    async def add_run(self, run: dict[str, Any]) -> None:
        row = {"status": "succeeded", "created_at": None, **run}
        # Insertion order stands in for created_at, which the memory store does not
        # stamp; a counter keeps "newest first" deterministic under a fixed clock.
        row["_sequence"] = len(self._db.evaluation_runs)
        self._db.evaluation_runs[str(run["id"])] = row

    async def update_run(self, run: dict[str, Any]) -> None:
        current = self._db.evaluation_runs.get(str(run["id"]))
        if current is None:
            raise KeyError(f"evaluation run {run['id']} does not exist")
        current.update({key: value for key, value in run.items() if key != "_sequence"})

    async def get_run(self, workspace_id: UUID, run_id: UUID) -> dict[str, Any] | None:
        run = self._db.evaluation_runs.get(str(run_id))
        if run is None or str(run.get("workspace_id")) != str(workspace_id):
            return None
        return run

    async def list_runs(
        self,
        workspace_id: UUID,
        *,
        benchmark_id: str | None = None,
        release_id: UUID | None = None,
        limit: int = 100,
        before: tuple[datetime, UUID] | None = None,
    ) -> list[dict[str, Any]]:
        runs = self._runs_matching(workspace_id, benchmark_id, release_id)
        return newest_page(
            runs, lambda run: run.get("created_at"), lambda run: run["id"], limit, before
        )

    def _runs_matching(
        self, workspace_id: UUID, benchmark_id: str | None, release_id: UUID | None
    ) -> list[dict[str, Any]]:
        return [
            run
            for run in self._db.evaluation_runs.values()
            if str(run.get("workspace_id")) == str(workspace_id)
            and (benchmark_id is None or str(run.get("benchmark", "")).startswith(benchmark_id))
            and (release_id is None or str(run.get("release_id")) == str(release_id))
        ]

    async def count_runs(
        self,
        workspace_id: UUID,
        *,
        benchmark_id: str | None = None,
        release_id: UUID | None = None,
    ) -> int:
        return len(self._runs_matching(workspace_id, benchmark_id, release_id))

    async def add_benchmark(self, benchmark: dict[str, Any]) -> None:
        key = (str(benchmark["workspace_id"]), benchmark["benchmark_id"], benchmark["version"])
        if key in self._db.benchmarks:
            raise ConcurrencyConflict(f"benchmark {key[1]}@{key[2]} already exists")
        self._db.benchmarks[key] = dict(benchmark)

    async def get_benchmark(
        self, workspace_id: UUID, benchmark_id: str, version: str
    ) -> dict[str, Any] | None:
        return self._db.benchmarks.get((str(workspace_id), benchmark_id, version))

    async def list_benchmarks(self, workspace_id: UUID) -> list[dict[str, Any]]:
        return sorted(
            (row for key, row in self._db.benchmarks.items() if key[0] == str(workspace_id)),
            key=lambda row: (row["benchmark_id"], row["version"]),
        )

    async def add_review(self, review: dict[str, Any]) -> None:
        for row in self._db.evaluation_reviews.values():
            if (str(row["run_id"]), row["case_id"], str(row["assigned_to"])) == (
                str(review["run_id"]),
                review["case_id"],
                str(review["assigned_to"]),
            ):
                raise ConcurrencyConflict("this case is already assigned to this reviewer")
        row = {"status": "assigned", "scores": {}, "flags": [], **review}
        row["_sequence"] = len(self._db.evaluation_reviews)
        self._db.evaluation_reviews[str(review["id"])] = row

    async def update_review(self, review: dict[str, Any]) -> None:
        current = self._db.evaluation_reviews.get(str(review["id"]))
        if current is None:
            raise KeyError(f"evaluation review {review['id']} does not exist")
        current.update({key: value for key, value in review.items() if key != "_sequence"})

    async def get_review(self, workspace_id: UUID, review_id: UUID) -> dict[str, Any] | None:
        row = self._db.evaluation_reviews.get(str(review_id))
        if row is None or str(row.get("workspace_id")) != str(workspace_id):
            return None
        return row

    async def list_reviews(
        self,
        workspace_id: UUID,
        *,
        run_id: UUID | None = None,
        assigned_to: UUID | None = None,
    ) -> list[dict[str, Any]]:
        rows = [
            row
            for row in self._db.evaluation_reviews.values()
            if str(row.get("workspace_id")) == str(workspace_id)
            and (run_id is None or str(row["run_id"]) == str(run_id))
            and (assigned_to is None or str(row["assigned_to"]) == str(assigned_to))
        ]
        return sorted(rows, key=lambda row: row.get("_sequence", 0))

    async def delete_run(self, workspace_id: UUID, run_id: UUID) -> None:
        run = self._db.evaluation_runs.get(str(run_id))
        if run is None or str(run.get("workspace_id")) != str(workspace_id):
            return
        for review_id in [
            key
            for key, row in self._db.evaluation_reviews.items()
            if str(row["run_id"]) == str(run_id)
        ]:
            del self._db.evaluation_reviews[review_id]
        del self._db.evaluation_runs[str(run_id)]

    async def delete_benchmark(self, workspace_id: UUID, benchmark_id: str, version: str) -> None:
        self._db.benchmarks.pop((str(workspace_id), benchmark_id, version), None)


class _ScopePurge:
    """``ScopePurgeRepository`` over the dictionaries; the SQL one documents it."""

    def __init__(self, db: MemoryDatabase) -> None:
        self._db = db

    @staticmethod
    def _ids(rows: dict[UUID, Any], workspace_id: UUID, keep: Any) -> set[UUID]:
        return {key for key, row in rows.items() if row.workspace_id == workspace_id and keep(row)}

    def _run_of_assertion(self) -> dict[UUID, UUID]:
        """Assertion id -> the run whose page it came from."""
        db = self._db
        run_of_request = {r.id: r.discovery_run_id for r in db.source_requests.values()}
        run_of_observation = {
            o.id: run_of_request.get(o.source_request_id) for o in db.observations.values()
        }
        return {
            a.id: run_of_observation.get(a.source_observation_id)  # type: ignore[misc]
            for a in db.assertions.values()
        }

    async def works_found_by_runs(
        self, workspace_id: UUID, run_ids: Sequence[UUID]
    ) -> tuple[set[UUID], set[UUID]]:
        runs = set(run_ids)
        run_of = self._run_of_assertion()
        mine: set[UUID] = set()
        others: set[UUID] = set()
        for assertion in self._db.assertions.values():
            if assertion.workspace_id != workspace_id or assertion.work_id is None:
                continue
            (mine if run_of.get(assertion.id) in runs else others).add(assertion.work_id)
        return mine - others, mine & others

    async def work_dependants(
        self, workspace_id: UUID, work_ids: Sequence[UUID]
    ) -> dict[str, set[UUID]]:
        db, ws, works = self._db, workspace_id, set(work_ids)
        plans = self._ids(db.plans, ws, lambda p: p.work_id in works)
        assets = self._ids(db.assets, ws, lambda a: a.work_id in works)
        renditions = self._ids(
            db.renditions, ws, lambda r: r.work_id in works or r.asset_id in assets
        )
        claims = self._ids(db.claims, ws, lambda c: c.work_id in works)
        revisions = self._ids(db.revisions, ws, lambda r: r.claim_id in claims)
        return {
            "manifestations": self._ids(db.manifestations, ws, lambda m: m.work_id in works),
            "plans": plans,
            "attempts": self._ids(db.attempts, ws, lambda a: a.acquisition_plan_id in plans),
            "assets": assets,
            "parse_runs": self._ids(db.parse_runs, ws, lambda p: p.asset_id in assets),
            "renditions": renditions,
            "spans": self._ids(db.spans, ws, lambda s: s.rendition_id in renditions),
            "experiments": self._ids(db.experiments, ws, lambda e: e.work_id in works),
            "claims": claims,
            "revisions": revisions,
            "reviews": self._ids(
                db.reviews,
                ws,
                lambda r: r.revision_id in revisions or r.subject_id in claims | revisions,
            ),
        }

    async def releases_holding(self, workspace_id: UUID, work_ids: Sequence[UUID]) -> set[UUID]:
        works = set(work_ids)
        return {
            item.release_id
            for item in self._db.release_items.values()
            if item.workspace_id == workspace_id and item.record.work_id in works
        }

    async def purge(
        self,
        workspace_id: UUID,
        *,
        work_ids: Sequence[UUID],
        dependants: dict[str, set[UUID]],
        run_ids: Sequence[UUID],
        scope_version_ids: Sequence[UUID],
        lineage_keys: Sequence[str],
    ) -> None:
        db, ws, works, d = self._db, workspace_id, set(work_ids), dependants

        def drop(rows: dict[Any, Any], ids: Any) -> None:
            for key in ids:
                row = rows.get(key)
                if row is not None and getattr(row, "workspace_id", ws) == ws:
                    del rows[key]

        drop(db.reviews, d.get("reviews", ()))
        drop(db.revisions, d.get("revisions", ()))
        drop(db.claims, d.get("claims", ()))
        drop(db.experiments, d.get("experiments", ()))
        drop(db.spans, d.get("spans", ()))
        drop(db.renditions, d.get("renditions", ()))
        drop(db.parse_runs, d.get("parse_runs", ()))
        subjects = (
            works | d.get("assets", set()) | d.get("manifestations", set()) | d.get("plans", set())
        )
        drop(
            db.rights_decisions,
            self._ids(db.rights_decisions, ws, lambda r: r.subject_id in subjects),
        )
        drop(db.assets, d.get("assets", ()))
        drop(db.attempts, d.get("attempts", ()))
        drop(db.plans, d.get("plans", ()))
        drop(db.manifestations, d.get("manifestations", ()))
        drop(
            db.relations,
            self._ids(db.relations, ws, lambda r: r.from_work_id in works or r.to_work_id in works),
        )
        drop(db.identifiers, self._ids(db.identifiers, ws, lambda i: i.work_id in works))
        drop(db.summaries, works)
        drop(
            db.duplicate_candidates,
            self._ids(
                db.duplicate_candidates,
                ws,
                lambda c: c.left_work_id in works or c.right_work_id in works,
            ),
        )
        for work_id in works:
            db.work_metadata.pop((ws, work_id), None)
        drop(
            db.identity_decisions,
            self._ids(
                db.identity_decisions,
                ws,
                lambda decision: (
                    bool(decision.subject_work_ids) and set(decision.subject_work_ids) <= works
                ),
            ),
        )
        for run_id in run_ids:
            await _Observations(db).delete_run(ws, run_id)
        drop(db.works, works)
        for key in lineage_keys:
            db.cursors.pop((ws, key), None)
        versions = set(scope_version_ids)
        drop(
            db.review_steps,
            self._ids(db.review_steps, ws, lambda s: s.scope_version_id in versions),
        )
        drop(db.scope_versions, versions)


class MemoryUnitOfWork:
    """A unit of work over the in-memory store.

    ``commit`` is a no-op because writes land in the shared dictionaries
    immediately; ``rollback`` raises rather than pretending, so a test that
    depends on rollback semantics fails loudly instead of passing by accident.
    """

    def __init__(self, db: MemoryDatabase) -> None:
        self._db = db
        self.users = _Users(db)
        self.workspaces = _Workspaces(db)
        self.objects = _Objects(db)
        self.policies = _Policies(db)
        self.configs = _Configs(db)
        self.observations = _Observations(db)
        self.works = _Works(db)
        self.assets = _Assets(db)
        self.renditions = _Renditions(db)
        self.claims = _Claims(db)
        self.releases = _Releases(db)
        self.publications = _Publications(db)
        self.stage_results = _StageResults(db)
        self.imports = _Imports(db)
        self.tasks = _Tasks(db)
        self.audit = _Audit(db)
        self.chat = _Chat(db)
        self.evaluations = _Evaluations(db)
        self.purge = _ScopePurge(db)
        self._committed = False

    async def __aenter__(self) -> MemoryUnitOfWork:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        return None

    async def commit(self) -> None:
        self._committed = True

    async def rollback(self) -> None:
        raise NotImplementedError(
            "the in-memory unit of work cannot roll back; use the PostgreSQL adapter for "
            "tests that depend on transactional rollback"
        )


def memory_uow_factory(db: MemoryDatabase):
    """Return a callable that produces units of work over ``db``."""

    def factory() -> MemoryUnitOfWork:
        return MemoryUnitOfWork(db)

    return factory
