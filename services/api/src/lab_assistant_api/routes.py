"""HTTP routes.

Conventions the whole API keeps:

* no pipeline logic in a route — every handler delegates to an application
  service, so the same operation behaves identically from the CLI or a worker;
* problem-details errors, so a client can branch on ``error_class`` rather than
  parsing prose;
* cursor pagination on collections;
* server-sent events for progress and token streaming only, never as the sole
  record of what happened.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Annotated, Any, Literal
from uuid import UUID

import structlog
from fastapi import APIRouter, Body, Depends, File, Form, Query, Request, Response, UploadFile
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from lab_assistant.adapters.connectors.seed_lookup import SeedLookupService, build_queries
from lab_assistant.application.abstract_fallback import AbstractFallbackService
from lab_assistant.application.accounts import MemberView, RoleChoice, invitation_state
from lab_assistant.application.acquisition import AcquisitionService
from lab_assistant.application.acquisition_export import (
    AcquisitionExportService,
    rows_csv,
    rows_zip,
)
from lab_assistant.application.analytics import AnalyticsService
from lab_assistant.application.bulk_review import (
    SKIP_REASONS,
    BulkReviewService,
    MergePlan,
    paper,
)
from lab_assistant.application.chat import ChatService
from lab_assistant.application.collection_progress import CollectionProgressService
from lab_assistant.application.context import ActorContext
from lab_assistant.application.datasheets import DatasheetService
from lab_assistant.application.discovery import DiscoveryService
from lab_assistant.application.export import ExportService
from lab_assistant.application.fetch_report import FetchReportService
from lab_assistant.application.fetch_report import group as report_group
from lab_assistant.application.fetching import FetchQueue
from lab_assistant.application.identity_conflicts import IdentityConflictService
from lab_assistant.application.invitation_email import InvitationEmailService
from lab_assistant.application.mirror_access import MirrorAccessService
from lab_assistant.application.parse_quality import ParseQualityLimits, ParseQualityService
from lab_assistant.application.reconciliation import IdentityService
from lab_assistant.application.refresh import RefreshService
from lab_assistant.application.releases import ReleaseDraftRequest, ReleaseService
from lab_assistant.application.retrieval import RetrievalService
from lab_assistant.application.review import ReviewService
from lab_assistant.application.review_history import ReviewHistoryService
from lab_assistant.application.scope_access import (
    ScopeAccessService,
    collections_behind_releases,
    reachable_collections,
    reachable_scope_ids,
)
from lab_assistant.application.scope_deletion import ScopeDeletionService
from lab_assistant.application.scopes import ScopeService
from lab_assistant.application.screening import ScreeningService
from lab_assistant.application.task_activity import TaskActivityService
from lab_assistant.application.tasks import TaskQueue
from lab_assistant.application.usage import UsageService
from lab_assistant.contracts.errors import NotFound, PolicyDenied, ValidationFailure
from lab_assistant.contracts.events import AuditAction
from lab_assistant.contracts.policy import Effect
from lab_assistant.contracts.stage import StageName
from lab_assistant.domain.chat import UsageTotals
from lab_assistant.domain.claims import ReviewDecision
from lab_assistant.domain.installation import InstallationCapability
from lab_assistant.domain.review import (
    OVERRIDABLE_SKIPS,
    CandidateFilter,
    MergeRule,
    PairFilter,
    ReviewStepKind,
)
from lab_assistant.domain.scope import ConnectorPlanEntry, RelevancePolicy
from lab_assistant.domain.states import IdentityState, RelevanceState
from lab_assistant.domain.workspace import (
    Capability,
    Invitation,
    InvitationKind,
    MembershipStatus,
    Role,
)
from lab_assistant.evaluation.service import EvaluationService, benchmark_json, run_json
from lab_assistant.evaluation.workbench import (
    REVIEW_FLAGS,
    REVIEW_SCORES,
    EvaluationWorkbench,
    review_json,
)
from lab_assistant_api.deps import (
    ApiContainer,
    CurrentActor,
    CurrentToken,
    get_container,
    requires,
)
from lab_assistant_api.security import mint_token

__all__ = ["router"]

_log = structlog.get_logger("lab_assistant_api")


def _client_signal(request: Request) -> str | None:
    """The caller's network origin, as far as it can be trusted.

    Behind the supported reverse proxy this is the first hop in
    ``X-Forwarded-For``; without a proxy it is the socket address. It is a *signal*,
    not an identity — a shared NAT means several people share a bucket, which is why
    the per-account bucket exists alongside it.
    """
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip() or None
    client = request.client
    return client.host if client else None


router = APIRouter(prefix="/api/v1")

Container = Annotated[ApiContainer, Depends(get_container)]


# ── schemas ─────────────────────────────────────────────────────────────────
class LoginRequest(BaseModel):
    email: str
    password: str
    workspace: str | None = None


class LoginResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int
    user_id: UUID
    workspaces: list[dict[str, str]]


class InvitationRequest(BaseModel):
    email: str = Field(min_length=3, max_length=320)
    #: A built-in role's name, or the name of one this workspace defined.
    role: str = Field(default=Role.RESEARCHER.value, min_length=1, max_length=48)
    ttl_hours: int = Field(default=168, ge=1, le=720)
    #: A temporary password to send by hand, used once at sign-in, instead of a link.
    temporary_password: bool = False


class FirstPasswordRequest(BaseModel):
    """A temporary password exchanged for the person's own, which signs them in."""

    email: str = Field(min_length=3, max_length=320)
    temporary_password: str = Field(min_length=1, max_length=200)
    password: str = Field(min_length=1, max_length=1000)
    full_name: str | None = Field(default=None, max_length=200)


class InvitationTokenRequest(BaseModel):
    token: str = Field(min_length=16, max_length=200)


class AcceptInvitationRequest(BaseModel):
    token: str = Field(min_length=16, max_length=200)
    password: str = Field(min_length=1, max_length=1000)
    full_name: str | None = Field(default=None, max_length=200)


class MemberUpdateRequest(BaseModel):
    #: A built-in role's name, or the name of one this workspace defined.
    role: str | None = Field(default=None, min_length=1, max_length=48)
    status: MembershipStatus | None = None
    #: A number sets the member's own limit; an explicit null returns them to the
    #: installation default; leaving it out changes nothing.
    token_limit: int | None = Field(default=None, ge=0, le=2_000_000_000)


class AskRequest(BaseModel):
    question: str = Field(min_length=1, max_length=4000)
    top_k: int | None = Field(default=None, ge=1, le=50)
    alias: str = "current"
    #: Answer from one collection only, by its ``scope_id`` from ``GET
    #: /collections``. Left out, the answer comes from everything the asker may
    #: reach, which is wider than every collection: a paper no collection found
    #: belongs to none of them and is still answered from.
    scope_id: UUID | None = None


class EvaluationRunRequest(BaseModel):
    benchmark_id: str = Field(min_length=1, max_length=200)
    version: str = Field(min_length=1, max_length=100)
    release_id: UUID


class FeedbackRequest(BaseModel):
    message_id: UUID
    rating: int = Field(ge=1, le=5)
    comment: str | None = None
    flagged_handles: list[str] = Field(default_factory=list)


class SearchRequest(BaseModel):
    """Direct retrieval without generation.

    Behaviour is defined against the retrieval planner, not left implicit: the
    same policy filter, the same release resolution, the same citation handles.
    Only the generation step is skipped.
    """

    query: str = Field(min_length=1, max_length=2000)
    top_k: int | None = Field(default=None, ge=1, le=50)
    release_id: UUID | None = None
    alias: str = "current"
    #: Read the query as a search box does: "quoted phrases", or, -word.
    phrases: bool = True
    #: How passages are found: by their words, by their meaning, or both.
    match: Literal["both", "words", "meaning"] = "both"
    #: Search one collection only, by its ``scope_id`` from ``GET /collections``.
    #: Left out, the search covers everything the caller may reach.
    scope_id: UUID | None = None


class PassageRequest(BaseModel):
    """A search result to open in its paper, by the passage key search returned."""

    passage: str = Field(min_length=1, max_length=200)
    release_id: UUID | None = None
    alias: str = "current"


class ScopeRequest(BaseModel):
    name: str
    scientific_objective: str
    concepts: list[str] = Field(default_factory=list)
    exclusion_terms: list[str] = Field(default_factory=list)
    #: Share of concepts at or above which a paper is included; default 0.75.
    include_threshold: float | None = Field(default=None, ge=0, le=1)
    #: Share at or below which a paper with an abstract is excluded; default 0.25.
    exclude_threshold: float | None = Field(default=None, ge=0, le=1)
    intended_uses: list[str] = Field(default_factory=list)
    connectors: list[dict[str, Any]] = Field(default_factory=list)
    scope_id: UUID | None = None


class RelevanceRequest(BaseModel):
    relevance: RelevanceState
    reason_code: str
    note: str | None = None


class MergeRequest(BaseModel):
    keep_work_id: UUID
    merge_work_id: UUID
    reason_code: str
    note: str | None = None


class ReviewRequest(BaseModel):
    decision: ReviewDecision
    reason_code: str
    comment: str | None = None
    corrected_value: dict[str, Any] | None = None
    expected_revision_number: int | None = None
    reviewer_interpretation: bool = False


class ReleaseRequest(BaseModel):
    name: str
    semantic_version: str
    embedding_profile_ids: list[str] = Field(default_factory=lambda: ["hashing-v1"])
    parent_release_id: UUID | None = None
    include_claims: bool = True
    require_claim_review: bool = True


# ── auth ────────────────────────────────────────────────────────────────────
@router.post(
    "/auth/login",
    response_model=LoginResponse,
    dependencies=[requires(InstallationCapability.RECORD_INTERACTION)],
)
async def login(
    request: Request, container: Container, payload: LoginRequest = Body(...)
) -> LoginResponse:
    user = await container.accounts.authenticate(
        email=payload.email,
        password=payload.password,
        # Two buckets: one per account, one per origin. The origin is hashed before
        # it is stored, so the limiter does not create a log of who signed in from
        # where.
        client_signal=_client_signal(request),
    )
    workspaces = await container.accounts.current_workspaces(user.id)
    if not workspaces:
        async with container.context.uow_factory() as uow:
            memberships = await uow.workspaces.list_for_user(user.id)
        if memberships:
            # The password was right, so saying why is no oracle; it saves the
            # person from retrying a password that was never the problem.
            raise PolicyDenied(
                "your access to this workspace is suspended; ask an admin to reinstate it",
                context={"reason": "membership_suspended"},
            )
    selected = None
    if payload.workspace:
        selected = next((w.id for w in workspaces if w.slug == payload.workspace.lower()), None)
    elif workspaces:
        selected = workspaces[0].id
    token, _minted = mint_token(
        secret=container.settings.secret_key,
        user_id=user.id,
        auth_epoch=user.auth_epoch,
        ttl_minutes=container.settings.access_token_ttl_minutes,
        workspace_id=selected,
    )
    return LoginResponse(
        access_token=token,
        expires_in=container.settings.access_token_ttl_minutes * 60,
        user_id=user.id,
        workspaces=[{"id": str(w.id), "slug": w.slug, "name": w.display_name} for w in workspaces],
    )


@router.post(
    "/auth/logout",
    status_code=204,
    dependencies=[requires(InstallationCapability.RECORD_INTERACTION)],
)
async def logout(token: CurrentToken, container: Container) -> Response:
    """Revoke every token for this user.

    A logout that only forgets the cookie is not a revocation; bumping the epoch
    is, and it is the same mechanism an incident response uses.
    """
    await container.accounts.revoke_sessions(user_id=token.user_id, actor_id=token.user_id)
    return Response(status_code=204)


@router.get("/auth/me")
async def me(actor: CurrentActor, container: Container) -> dict[str, Any]:
    async with container.context.uow_factory() as uow:
        user = await uow.users.get(actor.user_id)
        workspace = await uow.workspaces.get(actor.workspace_id)
    if user is None or workspace is None:
        raise NotFound("account not found")
    return {
        "user_id": str(user.id),
        "email": user.email_display,
        "full_name": user.full_name,
        "workspace": {
            "id": str(workspace.id),
            "slug": workspace.slug,
            "name": workspace.display_name,
        },
        "role": actor.membership.role_key if actor.membership else None,
        # Said to every member, so the Ask page can tell them before they type.
        "chat_visible_to_admins": container.settings.chat_admin_access,
        # What this deployment is: a mirror shows its own pages and not the
        # publisher's. Presentation only; every route still checks.
        "installation_role": container.context.installation.role.value,
        "capabilities": sorted(
            c.value for c in (actor.membership.capabilities() if actor.membership else set())
        ),
    }


# ── members and invitations ─────────────────────────────────────────────────
# Accounts are interaction, not curation: a reader installation has members of its
# own to manage, so the writes declare RECORD_INTERACTION, which every role holds.
@router.get("/members")
async def list_members(actor: CurrentActor, container: Container) -> dict[str, Any]:
    members = await container.accounts.list_members(actor)
    usage = await UsageService(container.context).members_usage(actor)
    return {
        "items": [_member_json(view, usage.get(view.user.id), container) for view in members],
        "token_limit_default": container.settings.chat_token_limit_default,
        "chat_admin_access": container.settings.chat_admin_access,
    }


@router.get("/members/{user_id}/sessions")
async def member_sessions(
    user_id: UUID,
    actor: CurrentActor,
    container: Container,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    after: Annotated[str | None, Query()] = None,
) -> dict[str, Any]:
    """A member's conversations, newest first, for an admin. Audited; see `UsageService`."""
    sessions, total = await UsageService(container.context).member_sessions(
        actor, user_id=user_id, limit=limit, before=_history_cursor(after)
    )
    return {
        "items": [
            {**_session_json(session), "deleted": session.is_deleted} for session in sessions
        ],
        "total": total,
        "next_cursor": _newest_cursor(sessions, limit, lambda s: s.updated_at, lambda s: s.id),
    }


@router.get("/members/{user_id}/sessions/{session_id}")
async def member_session(
    user_id: UUID, session_id: UUID, actor: CurrentActor, container: Container
) -> dict[str, Any]:
    session, messages = await UsageService(container.context).member_session(
        actor, user_id=user_id, session_id=session_id
    )
    return {
        **_session_json(session),
        "deleted": session.is_deleted,
        "messages": [
            {
                **_message_json(message),
                "input_tokens": message.input_tokens,
                "output_tokens": message.output_tokens,
            }
            for message in messages
        ],
    }


@router.patch(
    "/members/{user_id}",
    dependencies=[requires(InstallationCapability.RECORD_INTERACTION)],
)
async def update_member(
    user_id: UUID,
    actor: CurrentActor,
    container: Container,
    payload: MemberUpdateRequest = Body(...),
) -> dict[str, Any]:
    view = await container.accounts.update_member(
        actor,
        user_id=user_id,
        role=payload.role,
        status=payload.status,
        token_limit=payload.token_limit,
        reset_token_limit="token_limit" in payload.model_fields_set and payload.token_limit is None,
    )
    usage = await UsageService(container.context).members_usage(actor)
    return _member_json(view, usage.get(user_id), container)


@router.post(
    "/members/{user_id}/revoke-sessions",
    dependencies=[requires(InstallationCapability.RECORD_INTERACTION)],
)
async def revoke_member_sessions(
    user_id: UUID, actor: CurrentActor, container: Container
) -> dict[str, Any]:
    """Sign a member out everywhere, without changing their access."""
    actor.require(Capability.MANAGE_MEMBERS)
    async with container.context.uow_factory() as uow:
        membership = await uow.workspaces.get_membership(actor.workspace_id, user_id)
    if membership is None:
        raise NotFound(f"member {user_id} not found")
    user = await container.accounts.revoke_sessions(user_id=user_id, actor_id=actor.user_id)
    return {"user_id": str(user.id), "auth_epoch": user.auth_epoch}


@router.get("/invitations")
async def list_invitations(actor: CurrentActor, container: Container) -> dict[str, Any]:
    invitations = await container.accounts.list_invitations(actor)
    now = container.context.now()
    return {
        "items": [
            {
                "id": str(item.id),
                "email": item.email_normalized,
                "role": item.role_name or item.role.value,
                "state": invitation_state(item, now).value,
                "kind": item.kind.value,
                "created_at": item.created_at.isoformat(),
                "expires_at": item.expires_at.isoformat(),
                "accepted_at": item.accepted_at.isoformat() if item.accepted_at else None,
                "invited_by": str(item.invited_by),
            }
            for item in invitations
        ]
    }


class RoleRequest(BaseModel):
    """A role of this workspace's own."""

    #: The stable name rules are written about. Lower-cased and trimmed; it
    #: cannot be a built-in role's name, and it never changes afterwards.
    name: str = Field(min_length=1, max_length=48)
    display_name: str | None = Field(default=None, max_length=120)
    description: str = Field(default="", max_length=500)
    #: Where its members' capabilities come from. Never ``admin``: an admin is
    #: let through every rule, so a role based on one could not be restricted.
    base_role: Role = Role.RESEARCHER


class RoleUpdateRequest(BaseModel):
    display_name: str | None = Field(default=None, max_length=120)
    description: str | None = Field(default=None, max_length=500)
    base_role: Role | None = None


def _role_json(choice: RoleChoice) -> dict[str, Any]:
    return {
        "id": str(choice.id) if choice.id else None,
        "name": choice.name,
        "display_name": choice.display_name,
        "description": choice.description,
        "base_role": choice.base_role.value,
        "custom": choice.custom,
        "members": choice.members,
        "capabilities": sorted(capability.value for capability in choice.capabilities),
    }


@router.get("/roles")
async def list_roles(actor: CurrentActor, container: Container) -> dict[str, Any]:
    """Every role a member can be given, and how many people hold each."""
    choices = await container.accounts.list_roles(actor)
    return {"items": [_role_json(choice) for choice in choices]}


@router.post(
    "/roles",
    status_code=201,
    dependencies=[requires(InstallationCapability.RECORD_INTERACTION)],
)
async def create_role(
    actor: CurrentActor, container: Container, payload: RoleRequest = Body(...)
) -> dict[str, Any]:
    """Define a role, for an audience the built-in ones do not name."""
    role = await container.accounts.create_role(
        actor,
        name=payload.name,
        display_name=payload.display_name,
        description=payload.description,
        base_role=payload.base_role,
    )
    return {
        "id": str(role.id),
        "name": role.slug,
        "display_name": role.display_name,
        "base_role": role.base_role.value,
    }


@router.patch(
    "/roles/{role_id}",
    dependencies=[requires(InstallationCapability.RECORD_INTERACTION)],
)
async def update_role(
    role_id: UUID,
    actor: CurrentActor,
    container: Container,
    payload: RoleUpdateRequest = Body(...),
) -> dict[str, Any]:
    """Correct a role's wording, or change what its members may do."""
    role = await container.accounts.update_role(
        actor,
        role_id=role_id,
        display_name=payload.display_name,
        description=payload.description,
        base_role=payload.base_role,
    )
    return {
        "id": str(role.id),
        "name": role.slug,
        "display_name": role.display_name,
        "base_role": role.base_role.value,
    }


@router.delete(
    "/roles/{role_id}",
    dependencies=[requires(InstallationCapability.RECORD_INTERACTION)],
)
async def delete_role(role_id: UUID, actor: CurrentActor, container: Container) -> dict[str, Any]:
    """Remove a role nobody holds, with every rule that named it."""
    removed = await container.accounts.delete_role(actor, role_id=role_id)
    return {"rules_removed": removed}


@router.post(
    "/invitations",
    status_code=201,
    dependencies=[requires(InstallationCapability.RECORD_INTERACTION)],
)
async def create_invitation(
    actor: CurrentActor, container: Container, payload: InvitationRequest = Body(...)
) -> dict[str, Any]:
    """Create an invitation and return its token, once.

    There is no mailer: the admin sends the link, or the temporary password,
    themselves. The token is never stored, so a lost one is replaced by inviting
    the address again.
    """
    invitation, token = await container.accounts.invite(
        actor,
        email=payload.email,
        role=payload.role,
        ttl_hours=payload.ttl_hours,
        kind=(
            InvitationKind.TEMPORARY_PASSWORD if payload.temporary_password else InvitationKind.LINK
        ),
    )
    return _created_invitation(invitation, token)


def _created_invitation(invitation: Invitation, token: str) -> dict[str, Any]:
    return {
        "id": str(invitation.id),
        "email": invitation.email_normalized,
        "role": invitation.role_name or invitation.role.value,
        "kind": invitation.kind.value,
        "expires_at": invitation.expires_at.isoformat(),
        # A link's token, or the temporary password as it is to be read and typed.
        "token": token,
    }


class EmailWording(BaseModel):
    subject: str = Field(min_length=1, max_length=200)
    body: str = Field(min_length=1, max_length=5000)


class InvitationEmailRequest(BaseModel):
    """The workspace's wording of each invitation email; null keeps the product's."""

    link: EmailWording | None = None
    temporary_password: EmailWording | None = None


@router.get("/invitation-email")
async def invitation_email(actor: CurrentActor, container: Container) -> dict[str, Any]:
    """The workspace's invitation email wording; null for a kind using the product's."""
    return await InvitationEmailService(container.context).view(actor)


@router.put(
    "/invitation-email",
    dependencies=[requires(InstallationCapability.RECORD_INTERACTION)],
)
async def set_invitation_email(
    payload: InvitationEmailRequest, actor: CurrentActor, container: Container
) -> dict[str, Any]:
    """Save the wording of both kinds. Each must still contain {link} or {password}."""
    return await InvitationEmailService(container.context).save(
        actor,
        {
            "link": payload.link.model_dump() if payload.link else None,
            "temporary_password": (
                payload.temporary_password.model_dump() if payload.temporary_password else None
            ),
        },
    )


class MirrorAccessRequest(BaseModel):
    """The whole list: every scope and release named is removed, the rest served."""

    withheld_scope_ids: list[UUID] = Field(default_factory=list, max_length=1000)
    withheld_release_ids: list[UUID] = Field(default_factory=list, max_length=1000)


@router.get("/mirror-access")
async def mirror_access(actor: CurrentActor, container: Container) -> dict[str, Any]:
    """On a mirror: its scopes and releases, and which ones it does not serve."""
    return await MirrorAccessService(container.context).view(actor)


@router.put(
    "/mirror-access",
    # A mirror's own setting: it decides what of the corpus it imported it serves.
    dependencies=[requires(InstallationCapability.IMPORT_LIBRARY)],
)
async def set_mirror_access(
    payload: MirrorAccessRequest, actor: CurrentActor, container: Container
) -> dict[str, Any]:
    """Stop serving these scopes and releases on this mirror, for everyone on it."""
    return await MirrorAccessService(container.context).save(
        actor,
        withheld_scope_ids=payload.withheld_scope_ids,
        withheld_release_ids=payload.withheld_release_ids,
    )


@router.post(
    "/invitations/{invitation_id}/regenerate",
    status_code=201,
    dependencies=[requires(InstallationCapability.RECORD_INTERACTION)],
)
async def regenerate_temporary_password(
    invitation_id: UUID, actor: CurrentActor, container: Container
) -> dict[str, Any]:
    """A new temporary password for the same person; the earlier one stops working."""
    invitation, token = await container.accounts.regenerate_temporary_password(
        actor, invitation_id=invitation_id
    )
    return _created_invitation(invitation, token)


@router.post(
    "/invitations/{invitation_id}/revoke",
    dependencies=[requires(InstallationCapability.RECORD_INTERACTION)],
)
async def revoke_invitation(
    invitation_id: UUID, actor: CurrentActor, container: Container
) -> dict[str, Any]:
    invitation = await container.accounts.revoke_invitation(actor, invitation_id=invitation_id)
    return {"id": str(invitation.id), "state": "revoked"}


@router.delete(
    "/invitations/{invitation_id}",
    status_code=204,
    dependencies=[requires(InstallationCapability.RECORD_INTERACTION)],
)
async def delete_invitation(
    invitation_id: UUID, actor: CurrentActor, container: Container
) -> Response:
    """Remove a revoked or expired invitation."""
    await container.accounts.delete_invitation(actor, invitation_id=invitation_id)
    return Response(status_code=204)


@router.post(
    "/invitations/preview",
    dependencies=[requires(InstallationCapability.RECORD_INTERACTION)],
)
async def preview_invitation(
    container: Container, payload: InvitationTokenRequest = Body(...)
) -> dict[str, Any]:
    """What an invitation offers. A POST so the token never lands in an access log."""
    invitation, workspace = await container.accounts.preview_invitation(token=payload.token)
    async with container.context.uow_factory() as uow:
        has_account = await uow.users.get_by_email(invitation.email_normalized) is not None
    return {
        "email": invitation.email_normalized,
        "role": invitation.role_name or invitation.role.value,
        "workspace": {"slug": workspace.slug, "name": workspace.display_name},
        "expires_at": invitation.expires_at.isoformat(),
        "has_account": has_account,
    }


@router.post(
    "/invitations/accept",
    response_model=LoginResponse,
    dependencies=[requires(InstallationCapability.RECORD_INTERACTION)],
)
async def accept_invitation(
    request: Request, container: Container, payload: AcceptInvitationRequest = Body(...)
) -> LoginResponse:
    """Redeem an invitation and sign in, in one step."""
    user, membership = await container.accounts.accept_invitation(
        token=payload.token,
        password=payload.password,
        full_name=payload.full_name,
        client_signal=_client_signal(request),
    )
    workspaces = await container.accounts.current_workspaces(user.id)
    token, _minted = mint_token(
        secret=container.settings.secret_key,
        user_id=user.id,
        auth_epoch=user.auth_epoch,
        ttl_minutes=container.settings.access_token_ttl_minutes,
        workspace_id=membership.workspace_id,
    )
    return LoginResponse(
        access_token=token,
        expires_in=container.settings.access_token_ttl_minutes * 60,
        user_id=user.id,
        workspaces=[{"id": str(w.id), "slug": w.slug, "name": w.display_name} for w in workspaces],
    )


@router.post(
    "/auth/first-sign-in",
    response_model=LoginResponse,
    dependencies=[requires(InstallationCapability.RECORD_INTERACTION)],
)
async def set_first_password(
    request: Request, container: Container, payload: FirstPasswordRequest = Body(...)
) -> LoginResponse:
    """Replace a temporary password with the person's own and sign in, in one step."""
    user, membership = await container.accounts.set_first_password(
        email=payload.email,
        temporary_password=payload.temporary_password,
        password=payload.password,
        full_name=payload.full_name,
        client_signal=_client_signal(request),
    )
    workspaces = await container.accounts.current_workspaces(user.id)
    token, _minted = mint_token(
        secret=container.settings.secret_key,
        user_id=user.id,
        auth_epoch=user.auth_epoch,
        ttl_minutes=container.settings.access_token_ttl_minutes,
        workspace_id=membership.workspace_id,
    )
    return LoginResponse(
        access_token=token,
        expires_in=container.settings.access_token_ttl_minutes * 60,
        user_id=user.id,
        workspaces=[{"id": str(w.id), "slug": w.slug, "name": w.display_name} for w in workspaces],
    )


@router.get("/chat/quota")
async def chat_quota(actor: CurrentActor, container: Container) -> dict[str, Any]:
    """The caller's own token allowance: limit, used, remaining."""
    return (await UsageService(container.context).allowance(actor)).as_dict()


# ── ask ─────────────────────────────────────────────────────────────────────
@router.post("/chat/sessions", dependencies=[requires(InstallationCapability.RECORD_INTERACTION)])
async def create_session(actor: CurrentActor, container: Container) -> dict[str, Any]:
    session = await ChatService(container.context).create_session(actor)
    return _session_json(session)


@router.get("/chat/sessions")
async def list_sessions(
    actor: CurrentActor,
    container: Container,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    after: Annotated[str | None, Query()] = None,
) -> dict[str, Any]:
    """The caller's conversations, newest first, a page at a time."""
    sessions, total = await ChatService(container.context).list_sessions(
        actor, limit=limit, before=_history_cursor(after)
    )
    return {
        "items": [_session_json(session) for session in sessions],
        "total": total,
        "next_cursor": _newest_cursor(sessions, limit, lambda s: s.updated_at, lambda s: s.id),
    }


@router.get("/chat/sessions/{session_id}")
async def get_session(
    session_id: UUID, actor: CurrentActor, container: Container
) -> dict[str, Any]:
    chat = ChatService(container.context)
    session, messages = await chat.get_session(actor, session_id=session_id)
    described = await chat.describe_answers(actor, messages)
    return {
        **_session_json(session),
        "messages": [_message_json(message, described.get(message.id)) for message in messages],
    }


@router.patch(
    "/chat/sessions/{session_id}",
    dependencies=[requires(InstallationCapability.RECORD_INTERACTION)],
)
async def rename_session(
    session_id: UUID,
    actor: CurrentActor,
    container: Container,
    title: Annotated[str, Body(embed=True)],
) -> dict[str, Any]:
    session = await ChatService(container.context).rename_session(
        actor, session_id=session_id, title=title
    )
    return _session_json(session)


@router.delete(
    "/chat/sessions/{session_id}",
    status_code=204,
    dependencies=[requires(InstallationCapability.RECORD_INTERACTION)],
)
async def delete_session(session_id: UUID, actor: CurrentActor, container: Container) -> Response:
    await ChatService(container.context).delete_session(actor, session_id=session_id)
    return Response(status_code=204)


@router.post(
    "/chat/sessions/{session_id}/messages",
    dependencies=[requires(InstallationCapability.RECORD_INTERACTION)],
)
async def ask(
    session_id: UUID,
    actor: CurrentActor,
    container: Container,
    payload: AskRequest = Body(...),
) -> StreamingResponse:
    """Stream an answer as server-sent events: sources, tokens, then done."""
    # Refused before the stream opens, so a used-up allowance is a 429 problem
    # document the client can branch on, not an error event mid-stream.
    await UsageService(container.context).require_allowance(actor)
    chat = ChatService(container.context)

    async def event_stream():
        try:
            async for event in chat.ask_stream(
                actor,
                session_id=session_id,
                question=payload.question,
                alias=payload.alias,
                top_k=payload.top_k,
                scope_id=payload.scope_id,
            ):
                yield _sse(event["type"], event["data"])
        except Exception as exc:  # the client needs a terminal event, not a hang
            from lab_assistant.contracts.errors import LabAssistantError

            detail = exc.detail if isinstance(exc, LabAssistantError) else "internal error"
            error_class = (
                exc.error_class.value if isinstance(exc, LabAssistantError) else "internal"
            )
            # The response already said 200, so the access log shows success:
            # without this line a failed answer leaves no trace on the server.
            # The question is not logged; the session id finds it.
            _log.error(
                "chat.answer_failed",
                session_id=str(session_id),
                error_class=error_class,
                detail=detail,
                exc_info=exc,
            )
            yield _sse("error", {"detail": detail, "error_class": error_class})

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            # Reverse proxies must not buffer a token stream.
            "X-Accel-Buffering": "no",
        },
    )


@router.get("/chat/messages/{message_id}/citations/{handle}")
async def resolve_citation(
    message_id: UUID, handle: str, actor: CurrentActor, container: Container
) -> dict[str, Any]:
    return await ChatService(container.context).resolve_citation(
        actor, message_id=message_id, handle=handle
    )


@router.post(
    "/feedback",
    status_code=201,
    dependencies=[requires(InstallationCapability.RECORD_INTERACTION)],
)
async def add_feedback(
    actor: CurrentActor, container: Container, payload: FeedbackRequest = Body(...)
) -> dict[str, str]:
    feedback = await ChatService(container.context).add_feedback(
        actor,
        message_id=payload.message_id,
        rating=payload.rating,
        comment=payload.comment,
        flagged_handles=tuple(payload.flagged_handles),
    )
    return {"id": str(feedback.id)}


# ── search ──────────────────────────────────────────────────────────────────
@router.post("/search", dependencies=[requires(InstallationCapability.SERVE_CORPUS)])
async def search(
    actor: CurrentActor, container: Container, payload: SearchRequest = Body(...)
) -> dict[str, Any]:
    """Passages that answer a query, with their papers, and no model involved.

    The retrieval Ask uses, the same access rules and release, stopped before
    generation: nothing is sent to a model, nothing is stored, no allowance is
    used. Each result says how it was found (its words, its meaning, or both).
    """
    from lab_assistant.application.chat import _release_label, source_payload

    actor.require(Capability.SEARCH)
    result = await RetrievalService(container.context).retrieve(
        actor,
        query=payload.query,
        release_id=payload.release_id,
        alias=payload.alias,
        top_k=payload.top_k,
        phrases=payload.phrases,
        match=payload.match,
        scope_id=payload.scope_id,
    )
    async with container.context.uow_factory() as uow:
        label = await _release_label(uow, actor.workspace_id, result.plan.release_id)

    def item(block) -> dict[str, Any]:
        provenance = result.handle_index[block.handle]
        key = provenance["chunk_key"]
        return {
            **source_payload(block, provenance),
            "passage": key,
            "score": result.scores.get(key),
            "found_by": list(result.found_by.get(key, ())),
        }

    return {
        "release_id": str(result.plan.release_id),
        "release_label": label,
        # Echoed back so a result read on its own says what it covered, rather
        # than leaving a narrowed search looking like a search of everything.
        "scope_id": str(payload.scope_id) if payload.scope_id else None,
        "classification": result.plan.classification,
        "retrieval_profile_version": result.plan.profile_version,
        "candidates_considered": result.candidate_count,
        # How much is withheld is a steward's number: it is the size of the
        # material this member cannot open. Every caller still learns *that* their
        # view is filtered, which is what they need in order to ask for access.
        "withheld_by_policy": (
            result.denied_count if actor.has(Capability.MANAGE_RELEASE) else None
        ),
        "results_filtered": result.denied_count > 0,
        "results": [item(block) for block in result.evidence],
        "claims": result.claims,
    }


@router.post("/search/context", dependencies=[requires(InstallationCapability.SERVE_CORPUS)])
async def search_context(
    actor: CurrentActor, container: Container, payload: PassageRequest = Body(...)
) -> dict[str, Any]:
    """A search result in its paper: its paragraph, and where in the paper it is."""
    actor.require(Capability.SEARCH)
    return await RetrievalService(container.context).open_passage(
        actor, chunk_key=payload.passage, release_id=payload.release_id, alias=payload.alias
    )


@router.get("/collections")
async def list_collections(actor: CurrentActor, container: Container) -> dict[str, Any]:
    """The collections this member may ask about: a name and an id for each.

    Not ``GET /scopes``. That one is the curation record and needs a curator;
    this is the menu Ask and Search put in front of everyone, so it holds only
    what a person needs to choose — and only the collections whose papers this
    caller may reach, so it never names one they would be refused.

    Choosing nothing is wider than choosing every entry here. A paper no
    collection found — uploaded by hand, or left behind when a discovery run was
    deleted — belongs under none of them and is answered from all the same.
    """
    if not (actor.has(Capability.ASK) or actor.has(Capability.SEARCH)):
        actor.require(Capability.SEARCH)
    async with container.context.uow_factory() as uow:
        versions = await reachable_collections(uow, container.context, actor)
    return {
        "items": [{"scope_id": str(version.scope_id), "name": version.name} for version in versions]
    }


# ── collections: scope and discovery ────────────────────────────────────────


def _builds_collections(actor: ActorContext) -> None:
    """Refuse anyone who does not build collections.

    A scope and its history are the curation record rather than the corpus: what
    was looked for, each source's query in its own syntax, the rules that decided
    a paper and the papers each decision touched. Whoever shapes a collection
    (``manage_scope``) or searches with one (``run_discovery``) reads it, and
    nobody else does — asking questions needs none of it, and a collection a
    member holds no grant for should not even be a name to them.

    Deliberately *not* narrowed to the collections the caller may reach. Reaching
    a collection's papers is a separate grant (``application/scope_access.py``),
    and a steward curates collections whose papers they may not read — that gap
    is what stops a grant being something its holder can widen for themselves.
    Narrowing here would hide from a steward the very collection they tend.
    """
    if not (actor.has(Capability.MANAGE_SCOPE) or actor.has(Capability.RUN_DISCOVERY)):
        actor.require(Capability.MANAGE_SCOPE)


@router.post(
    "/scopes",
    status_code=201,
    dependencies=[requires(InstallationCapability.CURATE_CORPUS)],
)
async def create_scope(
    actor: CurrentActor, container: Container, payload: ScopeRequest = Body(...)
) -> dict[str, Any]:
    scope = await ScopeService(container.context).create_version(
        actor, scope_id=payload.scope_id, **_scope_fields(payload)
    )
    return {"id": str(scope.id), "version": scope.version, "checksum": scope.config_checksum}


def _scope_fields(payload: ScopeRequest) -> dict[str, Any]:
    """The scope document a create or a correction writes, from the form."""
    return {
        "name": payload.name,
        "scientific_objective": payload.scientific_objective,
        "connector_plan": [
            ConnectorPlanEntry(
                connector_id=entry["connector_id"],
                connector_version=entry.get("connector_version", "1.0.0"),
                query=entry["query"],
                required=bool(entry.get("required", True)),
            )
            for entry in payload.connectors
        ],
        "concepts": tuple(c.strip() for c in payload.concepts if c.strip()),
        "exclusion_terms": tuple(t.strip() for t in payload.exclusion_terms if t.strip()),
        "relevance_policy": _relevance_policy(payload),
        "intended_uses": tuple(payload.intended_uses),
    }


def _relevance_policy(payload: ScopeRequest) -> RelevancePolicy:
    default = RelevancePolicy()
    include, exclude = payload.include_threshold, payload.exclude_threshold
    include = default.include_threshold if include is None else include
    exclude = default.exclude_threshold if exclude is None else exclude
    if exclude >= include:
        raise ValidationFailure(
            "the exclude threshold must be below the include threshold",
            context={"include_threshold": include, "exclude_threshold": exclude},
        )
    return default.model_copy(update={"include_threshold": include, "exclude_threshold": exclude})


@router.put(
    "/scopes/{scope_version_id}",
    dependencies=[requires(InstallationCapability.CURATE_CORPUS)],
)
async def update_scope_draft(
    scope_version_id: UUID,
    actor: CurrentActor,
    container: Container,
    payload: ScopeRequest = Body(...),
) -> dict[str, Any]:
    """Correct an unapproved version in place. ``scope_id`` in the body is ignored."""
    scope = await ScopeService(container.context).update_draft(
        actor, scope_version_id=scope_version_id, **_scope_fields(payload)
    )
    return {"id": str(scope.id), "version": scope.version, "checksum": scope.config_checksum}


@router.delete(
    "/scopes/{scope_version_id}",
    status_code=204,
    dependencies=[requires(InstallationCapability.CURATE_CORPUS)],
)
async def delete_scope_draft(
    scope_version_id: UUID, actor: CurrentActor, container: Container
) -> Response:
    await ScopeService(container.context).delete_draft(actor, scope_version_id=scope_version_id)
    return Response(status_code=204)


class ScopeDeletionRequest(BaseModel):
    #: The scope's name, typed by the person, as the confirmation.
    name: str


class ScopeAccessRequest(BaseModel):
    #: The role this rule speaks about, or null when it names one person. A
    #: built-in role's name, or the name of one this workspace defined.
    role: str | None = Field(default=None, min_length=1, max_length=48)
    #: The person this rule speaks about, or null when it names a role.
    user_id: UUID | None = None
    #: ``deny`` stops someone a role grant would otherwise let through.
    effect: Effect = Effect.ALLOW


@router.get("/scopes/{scope_version_id}/access")
async def scope_access(
    scope_version_id: UUID, actor: CurrentActor, container: Container
) -> dict[str, Any]:
    """Who may reach this scope's papers, and the roles and people to choose from."""
    return await ScopeAccessService(container.context).view(actor, scope_version_id)


@router.post(
    "/scopes/{scope_version_id}/access",
    dependencies=[requires(InstallationCapability.CURATE_CORPUS)],
    status_code=201,
)
async def grant_scope_access(
    scope_version_id: UUID,
    payload: ScopeAccessRequest,
    actor: CurrentActor,
    container: Container,
) -> dict[str, Any]:
    """Let a role, or one person, reach every version of this scope."""
    grant_id = await ScopeAccessService(container.context).allow(
        actor,
        scope_version_id,
        role=payload.role,
        user_id=payload.user_id,
        effect=payload.effect,
    )
    return {"id": str(grant_id)}


@router.delete(
    "/scopes/{scope_version_id}/access/{grant_id}",
    dependencies=[requires(InstallationCapability.CURATE_CORPUS)],
)
async def revoke_scope_access(
    scope_version_id: UUID, grant_id: UUID, actor: CurrentActor, container: Container
) -> Response:
    """Take one rule away. Anyone it was the only rule for stops reaching the scope."""
    await ScopeAccessService(container.context).revoke(actor, scope_version_id, grant_id)
    return Response(status_code=204)


@router.get("/scopes/{scope_version_id}/deletion")
async def preview_scope_deletion(
    scope_version_id: UUID, actor: CurrentActor, container: Container
) -> dict[str, Any]:
    """What deleting this version's whole scope would remove, and what stops it."""
    plan = await ScopeDeletionService(container.context).plan(actor, scope_version_id)
    return plan.view()


@router.post(
    "/scopes/{scope_version_id}/delete-scope",
    dependencies=[requires(InstallationCapability.CURATE_CORPUS)],
)
async def delete_scope(
    scope_version_id: UUID,
    payload: ScopeDeletionRequest,
    actor: CurrentActor,
    container: Container,
) -> dict[str, Any]:
    """Queue deleting every version of this version's scope, its runs and its papers.

    Only the typed name is checked here. Working out what goes and purging it are
    two passes over the workspace inside one transaction, which outran the
    gateway's read timeout and left a person unable to tell whether a destructive
    press had happened. Watch the task with ``scope_deletion_status``.
    """
    task = await ScopeDeletionService(container.context, container.orchestrator).start(
        actor, scope_version_id, confirm_name=payload.name
    )
    return {"task_id": str(task.id), "state": task.state.value}


@router.get("/scope-deletions/{task_id}")
async def scope_deletion_status(
    task_id: UUID, actor: CurrentActor, container: Container
) -> dict[str, Any]:
    """How the queued deletion is getting on, and its counts once it has settled.

    Its own route, not one under the scope: by the time it succeeds the scope it
    names is gone, and a status that 404s the moment it works is no status.
    """
    actor.require(Capability.MANAGE_SCOPE)
    async with container.context.uow_factory() as uow:
        task = await uow.tasks.get(actor.workspace_id, task_id)
    if task is None or task.stage is not StageName.SCOPE_DELETION:
        raise NotFound(f"no scope deletion {task_id}")
    return {
        "task_id": str(task.id),
        "state": task.state.value,
        "settled": task.state.is_settled,
        "counts": task.result.get("metrics") or None,
        "error": task.error_detail,
    }


@router.get("/scopes")
async def list_scopes(actor: CurrentActor, container: Container) -> dict[str, Any]:
    """Every scope in the workspace, for the people who build collections.

    Who those are, and why they are not the people who may reach the papers, is
    in :func:`_builds_collections`.
    """
    _builds_collections(actor)
    async with container.context.uow_factory() as uow:
        scopes = await uow.configs.list_scope_versions(actor.workspace_id)
    return {
        "items": [
            {
                "id": str(scope.id),
                "scope_id": str(scope.scope_id),
                "version": scope.version,
                "name": scope.name,
                "approval_state": scope.approval_state.value,
                "connectors": [entry.connector_id for entry in scope.connector_plan],
                # Everything the form edits, so a draft that fails its gate can be
                # reopened and saved as its next version instead of retyped.
                "scientific_objective": scope.scientific_objective,
                "concepts": list(scope.concepts),
                "exclusion_terms": list(scope.exclusion_terms),
                "relevance_policy": {
                    "include_threshold": scope.relevance_policy.include_threshold,
                    "exclude_threshold": scope.relevance_policy.exclude_threshold,
                },
                "intended_uses": list(scope.intended_uses),
                "created_at": scope.created_at.isoformat() if scope.created_at else None,
                "frozen_at": scope.frozen_at.isoformat() if scope.frozen_at else None,
                "connector_plan": [
                    {
                        "connector_id": entry.connector_id,
                        "query": entry.query,
                        "required": entry.required,
                    }
                    for entry in scope.connector_plan
                ],
            }
            for scope in scopes
        ]
    }


@router.post(
    "/scopes/{scope_version_id}/gate",
    dependencies=[requires(InstallationCapability.CURATE_CORPUS)],
)
async def scope_gate(
    scope_version_id: UUID,
    actor: CurrentActor,
    container: Container,
    gold_seed_hits: Annotated[int | None, Query()] = None,
) -> dict[str, Any]:
    report = await ScopeService(container.context).evaluate_gate(
        actor, scope_version_id=scope_version_id, gold_seed_hits=gold_seed_hits
    )
    return {
        "passed": report.passed,
        "blockers": list(report.blockers),
        "compiled_connectors": list(report.compiled_connectors),
        "gold_seed_recall": report.gold_seed_recall,
        "estimated_requests": report.estimated_requests,
    }


@router.post(
    "/scopes/{scope_version_id}/approve",
    dependencies=[requires(InstallationCapability.CURATE_CORPUS)],
)
async def approve_scope(
    scope_version_id: UUID,
    actor: CurrentActor,
    container: Container,
    gold_seed_hits: Annotated[int | None, Query()] = None,
) -> dict[str, Any]:
    scope = await ScopeService(container.context).approve(
        actor, scope_version_id=scope_version_id, gold_seed_hits=gold_seed_hits
    )
    return {"id": str(scope.id), "approval_state": scope.approval_state.value}


@router.post(
    "/discovery-runs",
    status_code=202,
    dependencies=[requires(InstallationCapability.ACQUIRE_SOURCES)],
)
async def start_discovery(
    actor: CurrentActor,
    container: Container,
    scope_version_id: Annotated[UUID, Body(embed=True)],
) -> dict[str, Any]:
    run, tasks = await DiscoveryService(container.context).start_run(
        actor, scope_version_id=scope_version_id
    )
    submitted = await container.orchestrator.submit_requests(
        tasks, workspace_id=actor.workspace_id, actor_id=actor.user_id, run_id=run.id
    )
    return {
        "run_id": str(run.id),
        "status": run.status.value,
        "run_fingerprint": run.run_fingerprint,
        "tasks": [str(task.id) for task in submitted],
    }


@router.get("/discovery-runs")
async def list_discovery_runs(
    actor: CurrentActor,
    container: Container,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    after: Annotated[str | None, Query()] = None,
) -> dict[str, Any]:
    """Discovery runs, newest first, a page at a time."""
    async with container.context.uow_factory() as uow:
        runs = await uow.observations.list_runs(
            actor.workspace_id, limit=limit, before=_history_cursor(after)
        )
        total = await uow.observations.count_runs(actor.workspace_id)
    return {
        "total": total,
        "next_cursor": _newest_cursor(runs, limit, lambda r: r.started_at, lambda r: r.id),
        "items": [
            {
                "id": str(run.id),
                "status": run.status.value,
                "started_at": run.started_at.isoformat() if run.started_at else None,
                "frozen_at": run.frozen_at.isoformat() if run.frozen_at else None,
                "degraded_reason": run.degraded_reason,
                "connectors": [
                    {
                        "connector_id": state.connector_id,
                        "required": state.required,
                        "outcome": state.outcome.value if state.outcome else None,
                        "records_seen": state.records_seen,
                        "declared_total": state.declared_total,
                        "accepted_degraded": state.accepted_degraded_by is not None,
                    }
                    for state in run.connector_states
                ],
                "metrics": run.metrics,
            }
            for run in runs
        ],
    }


@router.post(
    "/discovery-runs/{run_id}/sources/{connector_id}/retry",
    dependencies=[requires(InstallationCapability.ACQUIRE_SOURCES)],
)
async def retry_discovery_source(
    run_id: UUID, connector_id: str, actor: CurrentActor, container: Container
) -> dict[str, Any]:
    """Run one source of an unfrozen run again, from where its cursor stands."""
    task = await DiscoveryService(container.context).retry_source(
        actor, run_id=run_id, connector_id=connector_id
    )
    return {"task_id": str(task.id), "state": task.state.value, "connector_id": connector_id}


@router.post(
    "/discovery-runs/{run_id}/freeze",
    dependencies=[requires(InstallationCapability.ACQUIRE_SOURCES)],
)
async def freeze_discovery(
    run_id: UUID,
    actor: CurrentActor,
    container: Container,
    accept_degraded: Annotated[bool, Query()] = False,
) -> dict[str, Any]:
    run, tasks = await DiscoveryService(container.context).freeze_run(
        actor, run_id=run_id, force_accept_degraded=accept_degraded
    )
    submitted = await container.orchestrator.submit_requests(
        tasks, workspace_id=actor.workspace_id, actor_id=actor.user_id, run_id=run.id
    )
    return {
        "run_id": str(run.id),
        "status": run.status.value,
        "metrics": run.metrics,
        "tasks": [str(task.id) for task in submitted],
    }


@router.delete(
    "/discovery-runs/{run_id}",
    status_code=204,
    dependencies=[requires(InstallationCapability.ACQUIRE_SOURCES)],
)
async def delete_discovery_run(run_id: UUID, actor: CurrentActor, container: Container) -> Response:
    """Delete a run that produced no candidates in use; 409 says why not."""
    await DiscoveryService(container.context).delete_run(actor, run_id=run_id)
    return Response(status_code=204)


# ── organism and product lookup, for scope queries ──────────────────────────
class QueryTermsRequest(BaseModel):
    organism_terms: list[str] = Field(default_factory=list, max_length=60)
    product_terms: list[str] = Field(default_factory=list, max_length=60)


@router.get("/lookup/organism")
async def lookup_organism(
    actor: CurrentActor,
    container: Container,
    q: Annotated[str, Query(max_length=200)] = "",
    taxid: Annotated[int | None, Query(ge=1)] = None,
    resolve: Annotated[bool, Query()] = False,
) -> dict[str, Any]:
    """Typeahead over NCBI Taxonomy; with `taxid` or `resolve`, the full seed."""
    service = SeedLookupService(container.context)
    suggestions = await service.suggest_organisms(actor, q) if taxid is None else []
    seed = (
        await service.resolve_organism(actor, query=q, taxid=taxid)
        if taxid is not None or resolve
        else None
    )
    return {"query": q, "suggestions": suggestions, "seed": seed.as_dict() if seed else None}


@router.get("/lookup/product")
async def lookup_product(
    actor: CurrentActor,
    container: Container,
    q: Annotated[str, Query(max_length=200)] = "",
    cid: Annotated[int | None, Query(ge=1)] = None,
    resolve: Annotated[bool, Query()] = False,
) -> dict[str, Any]:
    """Typeahead over PubChem compounds; with `cid` or `resolve`, the full seed."""
    service = SeedLookupService(container.context)
    suggestions = await service.suggest_products(actor, q) if cid is None else []
    seed = (
        await service.resolve_product(actor, query=q, cid=cid)
        if cid is not None or resolve
        else None
    )
    return {"query": q, "suggestions": suggestions, "seed": seed.as_dict() if seed else None}


@router.post("/lookup/queries", dependencies=[requires(InstallationCapability.CURATE_CORPUS)])
async def lookup_queries(
    actor: CurrentActor, payload: QueryTermsRequest = Body(...)
) -> dict[str, Any]:
    """Each source's query for the chosen names. Pure: nothing is stored or fetched."""
    actor.require(Capability.MANAGE_SCOPE)
    return {"queries": build_queries(payload.organism_terms, payload.product_terms)}


# ── collections: identity decisions ─────────────────────────────────────────
def _paper_filter(
    title: Annotated[
        str | None, Query(description="words that must all appear in the title, comma-separated")
    ] = None,
    exclude: Annotated[
        str | None, Query(description="words none of which may appear in the title")
    ] = None,
    subject: Annotated[
        str | None, Query(description="subject terms, any one of which must appear")
    ] = None,
    year_from: Annotated[int | None, Query(ge=1000, le=3000)] = None,
    year_to: Annotated[int | None, Query(ge=1000, le=3000)] = None,
    kind: Annotated[str | None, Query(description="resource kinds, comma-separated")] = None,
    journal: Annotated[str | None, Query(description="text the journal name contains")] = None,
    source: Annotated[str | None, Query(description="a connector that found the paper")] = None,
    has_abstract: Annotated[bool | None, Query()] = None,
    language: Annotated[
        str | None,
        Query(description="languages, any one of which (two-letter codes, or unknown)"),
    ] = None,
    exclude_language: Annotated[
        str | None, Query(description="languages none of which (two-letter codes, or unknown)")
    ] = None,
    in_abstract: Annotated[
        bool, Query(description="match title words in the abstract and subject terms too")
    ] = False,
) -> CandidateFilter:
    """What a paper must be like, from query parameters: the candidate list's fields
    without its relevance and identity, so the acquisition queue searches alike."""
    return CandidateFilter(
        title_words=title,
        exclude_words=exclude,
        subject_terms=subject,
        year_from=year_from,
        year_to=year_to,
        resource_kinds=kind,
        journal=journal,
        source=source,
        has_abstract=has_abstract,
        languages=language,
        exclude_languages=exclude_language,
        search_abstract=in_abstract,
    )


def _candidate_filter(
    papers: Annotated[CandidateFilter, Depends(_paper_filter)],
    relevance: Annotated[RelevanceState | None, Query()] = None,
    identity_status: Annotated[IdentityState | None, Query()] = None,
) -> CandidateFilter:
    """The candidate filter, from query parameters; the same filter a bulk decision takes."""
    return papers.model_copy(update={"relevance": relevance, "identity_status": identity_status})


@router.get("/candidates")
async def list_candidates(
    actor: CurrentActor,
    container: Container,
    rule: Annotated[CandidateFilter, Depends(_candidate_filter)],
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    after: Annotated[UUID | None, Query(description="next_cursor from the previous page")] = None,
) -> dict[str, Any]:
    """One page of candidates matching the filter, with how many match in all.

    Keyset-paged: ``next_cursor`` is null on the last page. A run of tens of
    thousands of records is never sent to a browser in one response. Merged works
    are left out unless ``identity_status=merged`` asks for them.
    """
    from lab_assistant.application.reconciliation import canonical_metadata

    works, total = await BulkReviewService(container.context).candidates(
        actor, rule, limit=limit, after_id=after
    )
    ws = actor.workspace_id
    async with container.context.uow_factory() as uow:
        # A merged paper's records moved to the paper it was merged into, so its
        # own records say nothing; its summary kept what they said. Without it the
        # list showed every merged paper as "Untitled".
        # Every row's summary: its language, and for a merged paper what its own
        # records said before they moved.
        summaries = await uow.works.get_summaries(ws, [work.id for work in works])
        items = []
        for work in works:
            assertions = await uow.observations.list_assertions(ws, work_id=work.id)
            metadata = canonical_metadata(list(assertions))
            summary = summaries.get(work.id)
            if work.merged_into_work_id is not None and not metadata.get("title"):
                # Follow a chain of merges to the paper that holds the records now.
                holder_id, seen = work.merged_into_work_id, {work.id}
                while holder_id not in seen:
                    seen.add(holder_id)
                    holder = await uow.works.get(ws, holder_id)
                    if holder is None or holder.merged_into_work_id is None:
                        break
                    holder_id = holder.merged_into_work_id
                held = await uow.observations.list_assertions(ws, work_id=holder_id)
                kept = canonical_metadata(list(held))
                metadata = {
                    **kept,
                    "title": (summary.title if summary else None) or kept.get("title"),
                    "year": (summary.year if summary else None) or kept.get("year"),
                    "journal": (summary.journal if summary else None) or kept.get("journal"),
                }
            identifiers = await uow.works.list_identifiers(ws, work.id)
            items.append(
                {
                    "work_id": str(work.id),
                    "title": metadata.get("title"),
                    "year": metadata.get("year"),
                    "journal": metadata.get("journal"),
                    "merged_into_work_id": (
                        str(work.merged_into_work_id) if work.merged_into_work_id else None
                    ),
                    "work_kind": work.work_kind.value,
                    "language": summary.language if summary else None,
                    "language_detected": bool(summary and summary.language_detected),
                    "identity_status": work.identity_status.value,
                    "relevance": work.relevance.value,
                    "retraction_status": work.retraction_status,
                    "identifiers": [
                        {"scheme": i.scheme.value, "value": i.value_display, "status": i.status}
                        for i in identifiers
                    ],
                    # Every canonical field can explain which assertions support it.
                    "provenance": metadata.get("_provenance", {}),
                }
            )
    next_cursor = str(works[-1].id) if len(works) == limit else None
    return {"items": items, "next_cursor": next_cursor, "total": total}


@router.get("/candidates/facets")
async def candidate_facets(actor: CurrentActor, container: Container) -> dict[str, Any]:
    """The values filters can take: kinds and sources with counts, and the year range.

    ``summarised`` below ``works`` means the filter index is still being built
    (``lab db backfill-review``): filters on title, year and the like see only the
    summarised works until it finishes.
    """
    return await BulkReviewService(container.context).facets(actor)


class BulkRelevanceRequest(BaseModel):
    relevance: RelevanceState
    #: Leave candidates someone has already decided as they are.
    only_unreviewed: bool = True
    #: False: a preview that changes nothing.
    apply: bool = False
    #: The ``step_id`` the first apply returned, so every chunk is one history step.
    step_id: UUID | None = None


@router.post(
    "/candidates/relevance/bulk",
    dependencies=[requires(InstallationCapability.CURATE_CORPUS)],
)
async def bulk_relevance(
    actor: CurrentActor,
    container: Container,
    rule: Annotated[CandidateFilter, Depends(_candidate_filter)],
    payload: BulkRelevanceRequest = Body(...),
) -> dict[str, Any]:
    """Include or exclude every candidate the filter (query parameters) matches.

    Preview first (``apply`` false): how many match and ten of them. An apply
    changes up to 1,000 and returns ``remaining``; repeat it until that is 0.
    """
    answer = await BulkReviewService(container.context).bulk_relevance(
        actor,
        rule,
        relevance=payload.relevance,
        only_unreviewed=payload.only_unreviewed,
        apply=payload.apply,
        step_id=payload.step_id,
    )
    if payload.apply and answer.get("applied") and _includes(payload.relevance):
        await _plan_included(container, actor, reason="bulk_relevance")
    return answer


def _queue_cursor(value: str | None) -> tuple[float, UUID] | None:
    if not value:
        return None
    try:
        similarity, last = value.split("|", 1)
        return float(similarity), UUID(last)
    except ValueError as error:
        raise ValidationFailure("after must be a next_cursor this endpoint returned") from error


def _pair_search(
    q: Annotated[
        str | None, Query(description="words that must all appear in either paper's title")
    ] = None,
    min_similarity: Annotated[float | None, Query(ge=0, le=1)] = None,
    year: Annotated[
        str | None,
        Query(
            pattern="^(same|different|unknown)$",
            description="same year, different years, or either year unknown",
        ),
    ] = None,
    authors: Annotated[
        str | None,
        Query(
            pattern="^(agree|differ|unknown)$",
            description="first authors agree, differ, or either is unknown",
        ),
    ] = None,
) -> PairFilter:
    """Which open pairs the queue shows, and the merge rule acts on."""
    return PairFilter(words=q, min_similarity=min_similarity, year=year, authors=authors)


@router.get("/candidates/conflicts")
async def list_conflicts(
    actor: CurrentActor,
    container: Container,
    search: Annotated[PairFilter, Depends(_pair_search)],
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    after: Annotated[str | None, Query(description="next_cursor from the previous page")] = None,
) -> dict[str, Any]:
    """How many works are in conflict, and one page of the open duplicate pairs found.

    Most similar first. A pair someone merged or dismissed is no longer open, so
    it leaves this list; each pair carries both papers so it can be judged here.
    """
    conflict_total = await IdentityService(container.context).count_conflicts(actor)
    rows, total, summaries = await BulkReviewService(container.context).duplicate_queue(
        actor,
        min_similarity=search.min_similarity,
        limit=limit,
        after=_queue_cursor(after),
        search=search,
    )
    dois = await _dois(
        container, actor, {w for row in rows for w in (row.left_work_id, row.right_work_id)}
    )
    last = rows[-1] if len(rows) == limit else None
    return {
        "conflict_total": conflict_total,
        "proposal_total": total,
        "next_cursor": f"{last.similarity!r}|{last.id}" if last else None,
        "duplicate_proposals": [
            {
                "id": str(row.id),
                "left_work_id": str(row.left_work_id),
                "right_work_id": str(row.right_work_id),
                "similarity": row.similarity,
                "year_gap": row.year_gap,
                "first_author_match": row.first_author_match,
                "left": paper(
                    row.left_work_id,
                    summaries.get(row.left_work_id),
                    dois=dois.get(row.left_work_id, []),
                ),
                "right": paper(
                    row.right_work_id,
                    summaries.get(row.right_work_id),
                    dois=dois.get(row.right_work_id, []),
                ),
            }
            for row in rows
        ],
    }


async def _dois(container: Any, actor: Any, work_ids: set[UUID]) -> dict[UUID, list[str]]:
    """The DOIs of the papers a merge view shows side by side."""
    async with container.context.uow_factory() as uow:
        return await uow.works.list_dois(actor.workspace_id, sorted(work_ids, key=str))


@router.post(
    "/duplicates/{candidate_id}/merge",
    dependencies=[requires(InstallationCapability.CURATE_CORPUS)],
)
async def merge_duplicate(
    candidate_id: UUID, actor: CurrentActor, container: Container
) -> dict[str, Any]:
    """Merge one open pair; the work with more identifiers is kept. 409 once handled."""
    decision = await BulkReviewService(container.context).merge_pair(actor, candidate_id)
    return {
        "decision_id": str(decision.id),
        "kept_work_id": str(decision.subject_work_ids[0]),
        "merged_work_id": str(decision.subject_work_ids[1]),
    }


@router.post(
    "/duplicates/{candidate_id}/dismiss",
    dependencies=[requires(InstallationCapability.CURATE_CORPUS)],
)
async def dismiss_duplicate(
    candidate_id: UUID, actor: CurrentActor, container: Container
) -> dict[str, Any]:
    """Two different papers: the pair leaves the queue and is never merged by a rule."""
    row = await BulkReviewService(container.context).dismiss(actor, candidate_id)
    return {"id": str(row.id), "status": row.status.value}


def _plan_view(
    plan: MergePlan, summaries: dict[UUID, Any], dois: dict[UUID, list[str]]
) -> dict[str, Any]:
    return {
        "considered": plan.considered,
        "accepted_pairs": plan.accepted_pairs,
        "groups": len(plan.groups),
        "works_merged": plan.works_merged,
        "skipped": [
            {
                "reason": reason,
                "description": SKIP_REASONS.get(reason, reason),
                "count": count,
                # Whether "merge these anyway" is offered for this reason.
                "overridable": reason in OVERRIDABLE_SKIPS,
                "examples": [
                    {
                        "similarity": row.similarity,
                        "left": paper(
                            row.left_work_id,
                            summaries.get(row.left_work_id),
                            dois=dois.get(row.left_work_id, []),
                        ),
                        "right": paper(
                            row.right_work_id,
                            summaries.get(row.right_work_id),
                            dois=dois.get(row.right_work_id, []),
                        ),
                    }
                    for row in plan.skipped_examples.get(reason, [])
                ],
            }
            for reason, count in sorted(plan.skipped.items(), key=lambda item: -item[1])
        ],
        "sample_groups": [
            {
                "similarity": max(row.similarity for row in rows),
                "papers": [
                    paper(work_id, summaries.get(work_id), dois=dois.get(work_id, []))
                    for work_id in group
                ],
            }
            for group, rows in zip(plan.groups[:12], plan.group_pairs[:12], strict=True)
        ],
    }


@router.post(
    "/duplicates/merge-rule/preview",
    dependencies=[requires(InstallationCapability.CURATE_CORPUS)],
)
async def preview_merge_rule(
    actor: CurrentActor,
    container: Container,
    search: Annotated[PairFilter, Depends(_pair_search)],
    rule: MergeRule = Body(...),
) -> dict[str, Any]:
    """What the rule would merge of the pairs the search finds. Changes nothing."""
    service = BulkReviewService(container.context)
    plan = await service.plan_merge(actor, rule, search=search)
    ids = {w for group in plan.groups[:12] for w in group}
    for rows in plan.skipped_examples.values():
        ids.update(w for row in rows for w in (row.left_work_id, row.right_work_id))
    async with container.context.uow_factory() as uow:
        summaries = await uow.works.get_summaries(actor.workspace_id, list(ids))
    return _plan_view(plan, summaries, await _dois(container, actor, ids))


@router.post(
    "/duplicates/merge-rule/apply",
    dependencies=[requires(InstallationCapability.CURATE_CORPUS)],
)
async def apply_merge_rule(
    actor: CurrentActor,
    container: Container,
    search: Annotated[PairFilter, Depends(_pair_search)],
    rule: MergeRule = Body(...),
    step_id: Annotated[UUID | None, Query()] = None,
) -> dict[str, Any]:
    """Merge up to 200 groups the rule accepts; repeat until ``remaining_groups`` is 0.

    Pass the ``step_id`` the first call returned to every later one, so the whole
    application is one step in the review history.
    """
    return await BulkReviewService(container.context).apply_merge(
        actor, rule, step_id=step_id, search=search
    )


# ── identity conflicts ─────────────────────────────────────────────────────
@router.get("/identity-conflicts")
async def list_identity_conflicts(
    actor: CurrentActor,
    container: Container,
    q: Annotated[str | None, Query(description="words that must all appear in the title")] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    after: Annotated[UUID | None, Query(description="next_cursor from the previous page")] = None,
) -> dict[str, Any]:
    """Papers in conflict, each with the other paper(s) involved and why."""
    return await IdentityConflictService(container.context).page(
        actor, words=tuple((q or "").split()), limit=limit, after=after
    )


@router.post(
    "/identity-conflicts/{work_id}/keep-separate",
    dependencies=[requires(InstallationCapability.CURATE_CORPUS)],
)
async def keep_conflict_separate(
    work_id: UUID, actor: CurrentActor, container: Container
) -> dict[str, Any]:
    """Different papers: this one is resolved, its identifiers stay where they are."""
    await IdentityConflictService(container.context).keep_separate(actor, work_id)
    return {"work_id": str(work_id), "identity_status": "resolved"}


@router.post(
    "/identity-conflicts/keep-separate",
    dependencies=[requires(InstallationCapability.CURATE_CORPUS)],
)
async def keep_conflicts_separate(
    actor: CurrentActor,
    container: Container,
    q: Annotated[str | None, Query(description="words that must all appear in the title")] = None,
) -> dict[str, int]:
    """Keep up to 200 of the conflicts the search finds separate; repeat until none remain."""
    return await IdentityConflictService(container.context).keep_all_separate(
        actor, words=tuple((q or "").split())
    )


@router.post(
    "/identity-conflicts/merge-same-paper",
    dependencies=[requires(InstallationCapability.CURATE_CORPUS)],
)
async def merge_conflicts_same_paper(
    actor: CurrentActor,
    container: Container,
    q: Annotated[str | None, Query(description="words that must all appear in the title")] = None,
) -> dict[str, int]:
    """Merge each conflict the search finds with its other paper; repeat until none remain."""
    return await IdentityConflictService(container.context).merge_all_same_paper(
        actor, words=tuple((q or "").split())
    )


# ── a scope's screening rules, and the review history ──────────────────────
@router.post(
    "/scopes/{scope_version_id}/rules/preview",
    dependencies=[requires(InstallationCapability.CURATE_CORPUS)],
)
async def preview_scope_rules(
    scope_version_id: UUID,
    actor: CurrentActor,
    container: Container,
    include_filter_decisions: bool = False,
) -> dict[str, Any]:
    """What applying this approved version's concepts and exclusion terms would change.

    Changes nothing. Candidates a person decided one by one, and merged records,
    are never changed and are counted apart. Candidates decided in bulk with a
    filter are re-screened only with ``include_filter_decisions``.

    Asked of whoever may apply it, and nobody else: the preview reads the scope
    and scores every candidate in the workspace, so it tells its caller what the
    rules are and what the corpus holds.
    """
    actor.require(Capability.DECIDE_IDENTITY)
    plan = await ScreeningService(container.context).plan(
        actor, scope_version_id, include_filter_decisions=include_filter_decisions
    )
    return plan.view()


class ApplyRulesRequest(BaseModel):
    #: The ``step_id`` the first apply returned, so every chunk is one history step.
    step_id: UUID | None = None
    #: Re-screen candidates decided in bulk with a filter, as the preview did.
    include_filter_decisions: bool = False


@router.post(
    "/scopes/{scope_version_id}/rules/apply",
    dependencies=[requires(InstallationCapability.CURATE_CORPUS)],
)
async def apply_scope_rules(
    scope_version_id: UUID,
    actor: CurrentActor,
    container: Container,
    payload: ApplyRulesRequest = Body(default_factory=ApplyRulesRequest),
) -> dict[str, Any]:
    """Make up to 1,000 of the preview's changes; repeat until ``remaining`` is 0."""
    answer = await ScreeningService(container.context).apply(
        actor,
        scope_version_id,
        step_id=payload.step_id,
        include_filter_decisions=payload.include_filter_decisions,
    )
    if answer.get("applied"):
        await _plan_included(container, actor, reason="scope_rules")
    return answer


def _history_cursor(value: str | None) -> tuple[datetime, UUID] | None:
    if not value:
        return None
    try:
        at, last = value.split("|", 1)
        return datetime.fromisoformat(at), UUID(last)
    except ValueError as error:
        raise ValidationFailure("after must be a next_cursor this endpoint returned") from error


#: Where a row without a timestamp sorts in a newest-first page, as the adapters say.
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


def _newest_cursor(rows: list[Any], limit: int, at: Any, ident: Any) -> str | None:
    """The cursor after a full newest-first page: its last row's ``time|id``."""
    if len(rows) < limit or not rows:
        return None
    last = rows[-1]
    return f"{(at(last) or _EPOCH).isoformat()}|{ident(last)}"


@router.get("/review/history")
async def review_history(
    actor: CurrentActor,
    container: Container,
    scope_version_id: Annotated[UUID | None, Query()] = None,
    kind: Annotated[list[ReviewStepKind] | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    after: Annotated[str | None, Query()] = None,
) -> dict[str, Any]:
    """The collection's review steps, newest first, optionally under one scope version.

    The same curation record as the scope list, and it carries more: every step
    names its scope version and the papers that step touched. So it is read by
    the same people (:func:`_builds_collections`).
    """
    _builds_collections(actor)
    steps, total, summaries, people = await ReviewHistoryService(container.context).page(
        actor,
        scope_version_id=scope_version_id,
        kinds=[k.value for k in kind] if kind else None,
        limit=limit,
        before=_history_cursor(after),
    )
    last = steps[-1] if len(steps) == limit else None
    return {
        "items": [
            {
                "id": str(step.id),
                "kind": step.kind.value,
                "scope_version_id": str(step.scope_version_id) if step.scope_version_id else None,
                "actor": people.get(step.actor_id) if step.actor_id else None,
                "rule": step.rule,
                "counts": step.counts,
                "papers": [paper(w, summaries.get(w)) for w in step.work_ids],
                "subject_id": str(step.subject_id) if step.subject_id else None,
                "note": step.note,
                "started_at": step.started_at.isoformat(),
                "finished_at": step.finished_at.isoformat() if step.finished_at else None,
            }
            for step in steps
        ],
        "total": total,
        "next_cursor": f"{last.started_at.isoformat()}|{last.id}" if last else None,
    }


@router.post(
    "/candidates/{work_id}/relevance",
    dependencies=[requires(InstallationCapability.CURATE_CORPUS)],
)
async def set_relevance(
    work_id: UUID,
    actor: CurrentActor,
    container: Container,
    payload: RelevanceRequest = Body(...),
) -> dict[str, Any]:
    work = await IdentityService(container.context).set_relevance(
        actor,
        work_id=work_id,
        relevance=payload.relevance,
        reason_code=payload.reason_code,
        note=payload.note,
    )
    if work.relevance.is_included:
        await _plan_included(container, actor, reason="relevance_set")
    return {"work_id": str(work.id), "relevance": work.relevance.value}


def _includes(relevance: Any) -> bool:
    value = getattr(relevance, "value", relevance)
    try:
        return RelevanceState(value).is_included
    except ValueError:
        return False


async def _plan_included(container: Any, actor: Any, *, reason: str) -> None:
    """Queue planning for what was just included, where this installation fetches."""
    from contextlib import suppress

    from lab_assistant.contracts.errors import LabAssistantError

    # An installation that does not acquire sources plans nothing; the relevance
    # change itself stands either way.
    with suppress(LabAssistantError):
        await FetchQueue(container.context, container.orchestrator).plan_included(
            actor, reason=reason
        )


@router.post(
    "/acquisition-plans/fetch-included",
    dependencies=[requires(InstallationCapability.ACQUIRE_SOURCES)],
)
async def fetch_included(actor: CurrentActor, container: Container) -> dict[str, Any]:
    """Queue the sweep: plan every included paper without a plan, try waiting fetches again.

    Waiting fetches go back in the queue only when an automatic route is left; a
    paper only a person can supply stays waiting for that person.

    The sweep reads every waiting fetch and every degraded parse, which is minutes
    of work on a corpus of this size, so it is queued rather than done here: the
    request used to race the gateway's read timeout and be cut off half done. The
    counts it used to return are read back from the task by ``fetch_included_status``.
    """
    queue = FetchQueue(container.context, container.orchestrator)
    task = await queue.start_sweep(actor, reason="fetch_included")
    return {"task_id": str(task.id), "state": task.state.value}


@router.get("/acquisition-plans/fetch-included/{task_id}")
async def fetch_included_status(
    task_id: UUID, actor: CurrentActor, container: Container
) -> dict[str, Any]:
    """How the queued sweep is getting on, and its counts once it has settled."""
    actor.require(Capability.ACQUIRE)
    async with container.context.uow_factory() as uow:
        task = await uow.tasks.get(actor.workspace_id, task_id)
    if task is None or task.stage is not StageName.ACQUISITION_SWEEP:
        raise NotFound(f"no fetch sweep {task_id}")
    return {
        "task_id": str(task.id),
        "state": task.state.value,
        "settled": task.state.is_settled,
        # The handler's metrics, present only once it has succeeded.
        "counts": task.result.get("metrics") or None,
        "error": task.error_detail,
    }


class AbstractFallbackRequest(BaseModel):
    #: Use a paper's abstract in place of a full text nobody could fetch.
    enabled: bool


@router.get(
    "/abstract-fallback",
    dependencies=[requires(InstallationCapability.ACQUIRE_SOURCES)],
)
async def abstract_fallback(actor: CurrentActor, container: Container) -> dict[str, Any]:
    """Whether abstracts stand in for missing full texts, and for how many papers."""
    return await AbstractFallbackService(container.context).view(actor)


@router.put(
    "/abstract-fallback",
    dependencies=[requires(InstallationCapability.ACQUIRE_SOURCES)],
)
async def set_abstract_fallback(
    payload: AbstractFallbackRequest, actor: CurrentActor, container: Container
) -> dict[str, Any]:
    """Record a steward's choice; off takes abstracts out of the next release."""
    return await AbstractFallbackService(container.context).set_enabled(actor, payload.enabled)


@router.post(
    "/abstract-fallback/build",
    dependencies=[requires(InstallationCapability.ACQUIRE_SOURCES)],
)
async def build_abstract_documents(actor: CurrentActor, container: Container) -> dict[str, Any]:
    """Build up to 500 abstract documents; repeat until ``remaining`` is 0."""
    return await AbstractFallbackService(container.context, container.orchestrator).build(actor)


class ParseLimitsRequest(BaseModel):
    #: Most share of paragraphs that may repeat, 0 to 1; null keeps each format's default.
    max_duplicate_paragraph_ratio: float | None = Field(default=None, ge=0, le=1)
    #: Whether the reference list must come out separate; null keeps the default.
    require_reference_separation: bool | None = None


@router.get("/collection-progress")
async def collection_progress(actor: CurrentActor, container: Container) -> dict[str, Any]:
    """How far the collection has got before publication, stage by stage."""
    return await CollectionProgressService(container.context).view(actor)


@router.get("/fetch-report")
async def fetch_report(actor: CurrentActor, container: Container) -> dict[str, Any]:
    """Every included paper's fetch by status: why each is there, and what would help."""
    return await FetchReportService(container.context).view(actor)


@router.get("/parse-quality-limits")
async def parse_quality_limits(actor: CurrentActor, container: Container) -> dict[str, Any]:
    """The two adjustable parse limits, each format's default, and why documents degrade."""
    return await ParseQualityService(container.context).view(actor)


@router.put(
    "/parse-quality-limits",
    dependencies=[requires(InstallationCapability.PROCESS_CONTENT)],
)
async def set_parse_quality_limits(
    actor: CurrentActor, container: Container, payload: ParseLimitsRequest = Body(...)
) -> dict[str, Any]:
    """New limits: new parses use them at once, degraded ones on the next fetch press."""
    return await ParseQualityService(container.context).set_limits(
        actor,
        ParseQualityLimits(
            max_duplicate_paragraph_ratio=payload.max_duplicate_paragraph_ratio,
            require_reference_separation=payload.require_reference_separation,
        ),
    )


@router.post("/decisions/merge", dependencies=[requires(InstallationCapability.CURATE_CORPUS)])
async def merge_works(
    actor: CurrentActor, container: Container, payload: MergeRequest = Body(...)
) -> dict[str, Any]:
    decision = await IdentityService(container.context).merge(
        actor,
        keep_work_id=payload.keep_work_id,
        merge_work_id=payload.merge_work_id,
        reason_code=payload.reason_code,
        note=payload.note,
    )
    return {"decision_id": str(decision.id), "after": decision.after}


@router.post(
    "/decisions/link-versions",
    dependencies=[requires(InstallationCapability.CURATE_CORPUS)],
)
async def link_versions(
    actor: CurrentActor,
    container: Container,
    preprint_work_id: Annotated[UUID, Body()],
    version_of_record_work_id: Annotated[UUID, Body()],
) -> dict[str, Any]:
    relation = await IdentityService(container.context).link_versions(
        actor,
        preprint_work_id=preprint_work_id,
        version_of_record_work_id=version_of_record_work_id,
    )
    return {"relation_id": str(relation.id), "kind": relation.kind.value}


# ── acquisition ─────────────────────────────────────────────────────────────
@router.get("/acquisition-plans")
async def list_plans(
    actor: CurrentActor,
    container: Container,
    papers: Annotated[CandidateFilter, Depends(_paper_filter)],
    status: Annotated[str | None, Query()] = None,
    q: Annotated[
        str | None,
        Query(description="words each in the paper's title or one of its identifiers (a DOI)"),
    ] = None,
    outcome: Annotated[
        str | None,
        Query(description="the latest attempt's outcome; none when none has answered yet"),
    ] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    after: Annotated[UUID | None, Query(description="next_cursor from the previous page")] = None,
) -> dict[str, Any]:
    """One page of the acquisition plans found, and how many plans are in each status.

    Besides status, words and the last answer, the candidate list's paper fields
    (title words, subject terms, journal, years, kind, source, language, abstract)
    narrow it the same way they narrow candidates.
    """
    words = tuple((q or "").split())
    filtered = papers != CandidateFilter()
    async with container.context.uow_factory() as uow:
        plans = await uow.assets.list_plans(
            actor.workspace_id,
            status=status,
            limit=limit,
            after_id=after,
            words=words,
            outcome=outcome,
            papers=papers,
        )
        searched = (
            await uow.assets.count_plans(
                actor.workspace_id, status=status, words=words, outcome=outcome, papers=papers
            )
            if words or outcome or filtered
            else None
        )
        status_counts = await uow.assets.count_plans_by_status(actor.workspace_id)
        # Which paper each plan is for: a plan id alone names nothing a person knows.
        summaries = await uow.works.get_summaries(
            actor.workspace_id, list(dict.fromkeys(plan.work_id for plan in plans))
        )
        items = []
        for plan in plans:
            attempts = await uow.assets.list_attempts(actor.workspace_id, plan_id=plan.id)
            identifiers = await uow.works.list_identifiers(actor.workspace_id, plan.work_id)
            files = await uow.assets.list_assets(actor.workspace_id, work_id=plan.work_id)
            items.append(
                {
                    "plan_id": str(plan.id),
                    "work_id": str(plan.work_id),
                    "paper": paper(plan.work_id, summaries.get(plan.work_id)),
                    # How the stored file was tied to the paper, and which version.
                    "file": (
                        {
                            "identity_verified": files[0].identity_verified,
                            "identity_basis": (files[0].metadata or {}).get("identity_basis"),
                            "version": (files[0].metadata or {}).get("version"),
                        }
                        if files
                        else None
                    ),
                    "identifiers": [
                        {"scheme": i.scheme.value, "value": i.value_display}
                        for i in identifiers
                        if i.scheme.is_strong
                    ],
                    "status": plan.status,
                    "routes": [route.value for route in plan.route_order],
                    "manifestation_ids": [str(i) for i in plan.manifestation_ids],
                    "attempts": [
                        {
                            "route": attempt.route.value,
                            "connector_id": attempt.connector_id,
                            "outcome": attempt.outcome.value if attempt.outcome else None,
                            "http_status": attempt.http_status,
                            "note": attempt.note,
                        }
                        for attempt in attempts
                    ],
                }
            )
    total = (
        searched
        if searched is not None
        else status_counts.get(status, 0)
        if status
        else sum(status_counts.values())
    )
    return {
        "items": items,
        "next_cursor": str(plans[-1].id) if len(plans) == limit else None,
        "total": total,
        "status_counts": status_counts,
    }


@router.get("/acquisition-plans/export.{fmt}")
async def export_plans(
    fmt: Literal["csv", "zip"],
    actor: CurrentActor,
    container: Container,
    papers: Annotated[CandidateFilter, Depends(_paper_filter)],
    status: Annotated[str | None, Query()] = None,
    q: Annotated[
        str | None,
        Query(description="words each in the paper's title or one of its identifiers (a DOI)"),
    ] = None,
    outcome: Annotated[
        str | None,
        Query(description="the latest attempt's outcome; none when none has answered yet"),
    ] = None,
    group: Annotated[
        str | None,
        Query(
            description="one of the fetch report's own figures instead of a queue search:"
            " ask:full_text, ask:abstract_only, ask:nothing, ask:in_progress, press:stale,"
            " press:no_task, press:europe_pmc, or publisher:<DOI prefix>"
        ),
    ] = None,
) -> Response:
    """Every plan the same search finds, with its links, for fetching papers by hand.

    ``csv`` is one file; ``zip`` holds CSVs of at most 100 rows each, every one
    with its header, numbered in the queue's order.

    ``status`` and ``outcome`` are the fetch report's two levels: a status is one
    of its panels, a status with an outcome one of that panel's "why" rows.

    ``group`` is one of that report's other figures, the ones no search of the
    queue can ask for because they cut across statuses: what Ask can use, what a
    press of Fetch included papers would move, one publisher's papers still
    without a full text. A figure is counted and selected by one rule, so it
    replaces the search rather than narrowing it, and it asks for what the report
    asks for. The figure, or the status and outcome, go into the filename, so
    downloads of different rows do not land on top of each other in a folder.
    """
    service = AcquisitionExportService(container.context)
    stem = f"acquisition-queue-{container.context.now().date().isoformat()}"
    if group is not None:
        if status or outcome or q or papers != CandidateFilter():
            raise ValidationFailure(
                "group is a figure of the fetch report, counted whole: ask for it alone"
            )
        figure = report_group(group)
        if figure is None:
            raise NotFound(f"the fetch report has no figure {group!r}")
        rows = await service.group_rows(actor, figure)
        parts: tuple[str | None, ...] = (figure.stem,)
    else:
        rows = await service.rows(
            actor, status=status, words=tuple((q or "").split()), outcome=outcome, papers=papers
        )
        parts = (status, outcome)
    for part in parts:
        # Into a header: only the characters a status, an outcome or a figure is made of.
        if part:
            stem += "-" + "".join(c for c in part if c.isalnum() or c in "_-.")
    body = rows_csv(rows) if fmt == "csv" else rows_zip(rows, stem)
    return Response(
        content=body,
        media_type="text/csv; charset=utf-8" if fmt == "csv" else "application/zip",
        headers={
            "Content-Disposition": f'attachment; filename="{stem}.{fmt}"',
            "Cache-Control": "no-store",
        },
    )


@router.post(
    "/assisted-acquisitions/{plan_id}",
    status_code=201,
    dependencies=[requires(InstallationCapability.ACQUIRE_SOURCES)],
)
async def assisted_upload(
    plan_id: UUID,
    actor: CurrentActor,
    container: Container,
    manifestation_id: Annotated[UUID, Form()],
    access_basis: Annotated[str, Form()],
    attestation: Annotated[str, Form()],
    upload: Annotated[UploadFile, File()],
) -> dict[str, Any]:
    """Complete the assisted loop: same validations, same plan, work resumes."""
    content = await upload.read()
    asset = await AcquisitionService(container.context).register_assisted_upload(
        actor,
        plan_id=plan_id,
        manifestation_id=manifestation_id,
        content=content,
        filename=upload.filename,
        access_basis=access_basis,
        attestation=attestation,
        declared_media_type=upload.content_type,
    )
    from lab_assistant.domain.assets import MalwareScanStatus, is_archive_only

    # Parsing is only queued for an asset that actually passed scanning. Queuing it
    # regardless produced a task that could never run — the parse worker refuses an
    # unscanned asset — and left the upload looking accepted. A blocked upload is
    # reported as blocked, with the reason. A licensed copy is archived: kept, and
    # never parsed (ADR-0031).
    scan_required = container.settings.malware_scan_required_for_uploads
    scan_passed = asset.malware_scan_status is MalwareScanStatus.PASSED
    archived = is_archive_only(asset)
    task_id: str | None = None
    if (scan_passed or not scan_required) and not archived:
        task = await container.orchestrator.submit(
            workspace_id=actor.workspace_id,
            actor_id=actor.user_id,
            stage=StageName.PARSING,
            inputs={"asset_id": str(asset.id)},
        )
        task_id = str(task.id)
    return {
        "asset_id": str(asset.id),
        "sha256": asset.sha256,
        "validation_status": asset.validation_status.value,
        "malware_scan_status": asset.malware_scan_status.value,
        "identity_verified": asset.identity_verified,
        "parse_task_id": task_id,
        "archived": archived,
        "blocked_reason": (
            None
            if task_id or archived
            else f"scanning did not pass ({asset.malware_scan_status.value}); "
            "a steward must resolve this before the document is parsed"
        ),
    }


@router.post(
    "/bulk-imports",
    dependencies=[requires(InstallationCapability.ACQUIRE_SOURCES)],
)
async def bulk_import(
    actor: CurrentActor,
    container: Container,
    files: Annotated[list[UploadFile], File()],
    access_basis: Annotated[str, Form()] = "institutional_subscription_copy",
    attestation: Annotated[str, Form()] = "",
    dry_run: Annotated[bool, Form()] = False,
) -> dict[str, Any]:
    """Match a batch of PDFs to waiting acquisitions, and import the clear matches.

    Each import is an assisted upload in every respect; see `BulkImportService`.
    With `dry_run` nothing is stored and the answer says what would happen.
    """
    from lab_assistant.application.bulk_import import MAX_FILES, BulkFile, BulkImportService
    from lab_assistant.contracts.errors import ValidationFailure

    if len(files) > MAX_FILES:
        raise ValidationFailure(f"at most {MAX_FILES} files per batch; split the folder")
    batch = [
        BulkFile(
            filename=upload.filename or "upload.pdf",
            content=await upload.read(),
            media_type=upload.content_type,
        )
        for upload in files
    ]
    results = await BulkImportService(container.context, container.orchestrator).run(
        actor,
        files=batch,
        access_basis=access_basis,
        attestation=attestation,
        dry_run=dry_run,
    )
    counts: dict[str, int] = {}
    for result in results:
        counts[result.outcome.value] = counts.get(result.outcome.value, 0) + 1
    return {"dry_run": dry_run, "counts": counts, "items": [r.as_dict() for r in results]}


# ── datasheets: extraction templates, runs, the working sheet ───────────────
class TemplateRequest(BaseModel):
    """A template as a JSON object, or as the YAML text of a template file."""

    definition: dict[str, Any] | None = None
    yaml: str | None = Field(default=None, max_length=200_000)


class ExtractionRunRequest(BaseModel):
    template: str | None = Field(default=None, max_length=300)
    rerun: bool = False


def _template_definition(payload: TemplateRequest) -> dict[str, Any]:
    from lab_assistant.contracts.errors import ValidationFailure

    if payload.definition is not None:
        return payload.definition
    if payload.yaml:
        import yaml

        try:
            loaded = yaml.safe_load(payload.yaml)
        except yaml.YAMLError as exc:
            raise ValidationFailure(
                "the template is not valid YAML", context={"problems": [str(exc)[:500]]}
            ) from exc
        if isinstance(loaded, dict):
            return loaded
    raise ValidationFailure("send the template as `definition` (JSON) or `yaml` (text)")


@router.get("/extraction/templates")
async def list_extraction_templates(actor: CurrentActor, container: Container) -> dict[str, Any]:
    return {"items": await DatasheetService(container.context).list_templates(actor)}


@router.post(
    "/extraction/templates",
    status_code=201,
    dependencies=[requires(InstallationCapability.CURATE_CORPUS)],
)
async def register_extraction_template(
    actor: CurrentActor, container: Container, payload: TemplateRequest = Body(...)
) -> dict[str, Any]:
    template, created = await DatasheetService(container.context).register_template(
        actor, _template_definition(payload)
    )
    return {**template, "created": created}


@router.post(
    "/extraction/templates/{template_id}/{version}/approve",
    dependencies=[requires(InstallationCapability.CURATE_CORPUS)],
)
async def approve_extraction_template(
    template_id: str, version: str, actor: CurrentActor, container: Container
) -> dict[str, Any]:
    return await DatasheetService(container.context).approve_template(
        actor, template_id=template_id, version=version
    )


@router.delete(
    "/extraction/templates/{template_id}/{version}",
    status_code=204,
    dependencies=[requires(InstallationCapability.CURATE_CORPUS)],
)
async def delete_extraction_template(
    template_id: str, version: str, actor: CurrentActor, container: Container
) -> Response:
    """Delete a draft template version that nothing has used."""
    await DatasheetService(container.context).delete_template(
        actor, template_id=template_id, version=version
    )
    return Response(status_code=204)


@router.get("/extraction/estimate")
async def estimate_extraction(
    actor: CurrentActor,
    container: Container,
    template: Annotated[str | None, Query(max_length=300)] = None,
) -> dict[str, Any]:
    estimate = await DatasheetService(container.context).estimate(actor, template=template)
    return estimate.as_dict()


@router.post(
    "/extraction/runs",
    status_code=202,
    dependencies=[requires(InstallationCapability.PROCESS_CONTENT)],
)
async def start_extraction_run(
    actor: CurrentActor, container: Container, payload: ExtractionRunRequest = Body(...)
) -> dict[str, Any]:
    return await DatasheetService(container.context, container.orchestrator).start_run(
        actor, template=payload.template, rerun=payload.rerun
    )


@router.get("/extraction/runs")
async def list_extraction_runs(
    actor: CurrentActor,
    container: Container,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    after: Annotated[str | None, Query()] = None,
) -> dict[str, Any]:
    """Extraction runs, newest first, a page at a time."""
    items, next_cursor, total = await DatasheetService(container.context).list_runs(
        actor, limit=limit, after=after
    )
    return {"items": items, "total": total, "next_cursor": next_cursor}


@router.post(
    "/extraction/runs/{run_id}/cancel",
    dependencies=[requires(InstallationCapability.PROCESS_CONTENT)],
)
async def cancel_extraction_run(
    run_id: UUID, actor: CurrentActor, container: Container
) -> dict[str, Any]:
    cancelled = await DatasheetService(container.context, container.orchestrator).cancel_run(
        actor, run_id=run_id
    )
    return {"run_id": str(run_id), "cancelled_tasks": cancelled}


@router.delete(
    "/extraction/runs/{run_id}",
    status_code=204,
    dependencies=[requires(InstallationCapability.PROCESS_CONTENT)],
)
async def delete_extraction_run(
    run_id: UUID, actor: CurrentActor, container: Container
) -> Response:
    """Delete a run in which every batch failed or was cancelled."""
    await DatasheetService(container.context).delete_run(actor, run_id=run_id)
    return Response(status_code=204)


@router.get("/extraction/rows")
async def extraction_rows(
    actor: CurrentActor,
    container: Container,
    template: Annotated[str | None, Query(max_length=300)] = None,
    q: Annotated[str | None, Query(max_length=200)] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    after: Annotated[str | None, Query()] = None,
) -> dict[str, Any]:
    """The working datasheet, a page of wide rows at a time; counts over all of it.

    ``q`` keeps the rows holding every word in any column. The CSV downloads stay
    whole: they are the sheet, not a view of it.
    """
    return await DatasheetService(container.context).sheet_page(
        actor, template=template, words=(q or "").split(), limit=limit, after=after
    )


@router.get("/extraction/rows.csv")
async def extraction_rows_csv(
    actor: CurrentActor,
    container: Container,
    template: Annotated[str | None, Query(max_length=300)] = None,
    shape: Annotated[str, Query(pattern="^(wide|long)$")] = "wide",
) -> Response:
    """The working datasheet as a CSV, formula-escaped like an export."""
    from lab_assistant.application.export import LONG_FORM_COLUMNS, _csv, _wide_csv

    long_form = await DatasheetService(container.context).rows(actor, template=template)
    body = _wide_csv(long_form) if shape == "wide" else _csv(long_form, LONG_FORM_COLUMNS)
    return Response(
        content=body,
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="working-datasheet-{shape}.csv"',
            "Cache-Control": "no-store",
        },
    )


# ── review ──────────────────────────────────────────────────────────────────
@router.get("/claims")
async def review_queue(
    actor: CurrentActor,
    container: Container,
    work_id: Annotated[UUID | None, Query()] = None,
    include_invalid: Annotated[bool, Query()] = False,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    after: Annotated[UUID | None, Query()] = None,
) -> dict[str, Any]:
    """Values waiting for review, a page at a time, ordered by claim."""
    service = ReviewService(container.context)
    items = await service.queue(
        actor, work_id=work_id, limit=limit, include_invalid=include_invalid, after_id=after
    )
    total = await service.queue_size(actor, work_id=work_id, include_invalid=include_invalid)
    return {
        "total": total,
        "next_cursor": str(items[-1].claim.id) if len(items) == limit else None,
        "items": [
            {
                "claim_id": str(item.claim.id),
                "revision_id": str(item.revision.id),
                "revision_number": item.revision.revision_number,
                "work_id": str(item.work_id),
                "predicate": item.claim.predicate,
                "subject": item.claim.subject_label,
                "value": item.revision.value,
                "validation_status": item.revision.validation_status,
                "validation_issues": list(item.revision.validation_issues),
                "abstention_reason": item.revision.abstention_reason.value,
                "review_status": item.revision.review_status.value,
                "proposal_source": item.revision.proposal_source.value,
                "evidence": list(item.evidence),
                "previous_revisions": [str(i) for i in item.previous_revisions],
                "conflicting_revisions": [str(i) for i in item.conflicting_revision_ids],
            }
            for item in items
        ],
    }


@router.post(
    "/reviews/{revision_id}",
    dependencies=[requires(InstallationCapability.CURATE_CORPUS)],
)
async def decide_review(
    revision_id: UUID,
    actor: CurrentActor,
    container: Container,
    payload: ReviewRequest = Body(...),
) -> dict[str, Any]:
    revision, review = await ReviewService(container.context).decide(
        actor,
        revision_id=revision_id,
        decision=payload.decision,
        reason_code=payload.reason_code,
        comment=payload.comment,
        corrected_value=payload.corrected_value,
        expected_revision_number=payload.expected_revision_number,
        reviewer_interpretation=payload.reviewer_interpretation,
    )
    return {
        "revision_id": str(revision.id),
        "revision_number": revision.revision_number,
        "review_status": revision.review_status.value,
        "review_id": str(review.id),
    }


@router.get("/reviews/correction-rate")
async def correction_rate(actor: CurrentActor, container: Container) -> dict[str, float]:
    return await ReviewService(container.context).correction_rate(actor)


# ── releases ────────────────────────────────────────────────────────────────
@router.post(
    "/corpus-releases",
    status_code=201,
    dependencies=[requires(InstallationCapability.PUBLISH_RELEASES)],
)
async def draft_release(
    actor: CurrentActor, container: Container, payload: ReleaseRequest = Body(...)
) -> dict[str, Any]:
    release, manifest, diff = await ReleaseService(container.context).draft(
        actor,
        ReleaseDraftRequest(
            name=payload.name,
            semantic_version=payload.semantic_version,
            embedding_profile_ids=tuple(payload.embedding_profile_ids),
            parent_release_id=payload.parent_release_id,
            include_claims=payload.include_claims,
            require_claim_review=payload.require_claim_review,
        ),
    )
    return {
        "release_id": str(release.id),
        "status": release.status.value,
        "manifest_sha256": release.manifest_sha256,
        "items": len(manifest.items),
        "diff": {
            "added": len(diff.added_work_ids),
            "changed": len(diff.changed_work_ids),
            "removed": len(diff.removed_work_ids),
            "unchanged": len(diff.unchanged_work_ids),
            "full_build": diff.is_full_build,
        },
    }


def _release_collections(
    scope_version_ids: tuple[UUID, ...],
    versions: dict[UUID, Any],
    current_name: dict[UUID, str],
    allowed: set[UUID] | None,
) -> tuple[list[dict[str, str]], bool]:
    """The collections a release was drawn from, as this reader may name them.

    A release says ``corpus@2026.12.17`` and nothing else, which tells nobody
    which literature it covers. The scope versions it recorded do, so they are
    read back here by name.

    Under the name it is called **now**, not the one recorded. The recorded
    version is kept as the id, because that is the record; the name is a label
    for a person who has to recognise which collection this is, and a steward
    who renamed one would not recognise the old name — the collections menu in
    Ask and Search shows the current name for the same reason.

    Only the collections this reader may reach, like ``GET /collections``: a
    collection someone holds no grant for should not become a name to them by
    way of a release that happens to list it. ``filtered`` says the release drew
    from more than they are being shown, so an incomplete list never reads as a
    complete one.
    """
    seen: set[UUID] = set()
    named: list[dict[str, str]] = []
    filtered = False
    for version_id in scope_version_ids:
        version = versions.get(version_id)
        if version is None or (allowed is not None and version.scope_id not in allowed):
            # Either no grant, or the version is gone. Both mean the same thing
            # to the reader — it drew from more than this — and neither is a
            # reason to name it.
            filtered = True
            continue
        if version.scope_id in seen:
            continue
        seen.add(version.scope_id)
        named.append(
            {
                "scope_version_id": str(version_id),
                "name": current_name.get(version.scope_id, version.name),
            }
        )
    named.sort(key=lambda entry: (entry["name"].lower(), entry["scope_version_id"]))
    return named, filtered


def _collections_payload(
    release: Any,
    worked_out: list[Any],
    versions: dict[UUID, Any],
    current_name: dict[UUID, str],
    allowed: set[UUID] | None,
) -> dict[str, Any]:
    """The collections to show for one release, and where they came from.

    A release drafted before releases recorded this has nothing to read back,
    and a published one cannot be given it afterwards: it is immutable, and a
    correction is a successor release. So the collections its papers belong to
    are worked out instead — the same rule, applied now rather than then.

    ``collections_recorded`` keeps the two apart. A recorded list is what that
    release was drawn from and will not change; a worked-out one is what its
    papers say today, and would answer differently if a discovery run were
    deleted. They are not the same claim, so they are not reported as one.
    """
    if release.scope_version_ids:
        named, filtered = _release_collections(
            tuple(release.scope_version_ids), versions, current_name, allowed
        )
        return {
            "collections": named,
            "collections_filtered": filtered,
            "collections_recorded": True,
        }
    named = [
        {
            "scope_version_id": str(version.id),
            "name": current_name.get(version.scope_id, version.name),
        }
        for version in worked_out
    ]
    named.sort(key=lambda entry: (entry["name"].lower(), entry["scope_version_id"]))
    # Nothing is being withheld: every collection this reader may reach was
    # considered, and one they may not would not be named either way.
    return {"collections": named, "collections_filtered": False, "collections_recorded": False}


@router.get("/corpus-releases")
async def list_releases(
    actor: CurrentActor,
    container: Container,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    after: Annotated[str | None, Query()] = None,
) -> dict[str, Any]:
    """Releases, newest first, a page at a time; every alias, whichever page.

    Each one names the collections it was drawn from, so a row says which
    literature it covers rather than only ``corpus@2026.12.17``. So does every
    alias, which otherwise reads as a uuid — and the alias is the one that
    matters most, because it is the release Ask is answering from right now.
    """
    async with container.context.uow_factory() as uow:
        releases = await uow.releases.list_releases(
            actor.workspace_id, limit=limit, before=_history_cursor(after)
        )
        total = await uow.releases.count_releases(actor.workspace_id)
        aliases = await uow.releases.list_aliases(actor.workspace_id)
        allowed = await reachable_scope_ids(uow, container.context, actor)
        scope_versions = await uow.configs.list_scope_versions(actor.workspace_id)
        # Aliases come whole whichever page is asked for, so the release one
        # points at need not be on this one — after a rollback it is deliberately
        # an older release. Fetched by id rather than looked up in the page,
        # because a page that happened to hold it would hide that.
        known = {release.id: release for release in releases}
        for alias in aliases:
            for pointed_at in (alias.release_id, alias.previous_release_id):
                if pointed_at is None or pointed_at in known:
                    continue
                found = await uow.releases.get(actor.workspace_id, pointed_at)
                if found is not None:
                    known[found.id] = found
        # Only where something recorded nothing, and once for the whole page:
        # the lookup is per collection, not per release, so this costs the same
        # whether one release needs it or every one does.
        worked_out: dict[UUID, list[Any]] = {}
        if any(not release.scope_version_ids for release in known.values()):
            worked_out = await collections_behind_releases(uow, container.context, actor)
    versions = {version.id: version for version in scope_versions}
    current_name: dict[UUID, str] = {}
    newest: dict[UUID, int] = {}
    for version in scope_versions:
        if version.scope_id not in newest or version.version > newest[version.scope_id]:
            newest[version.scope_id] = version.version
            current_name[version.scope_id] = version.name
    collections = {
        release_id: _collections_payload(
            release, worked_out.get(release_id, []), versions, current_name, allowed
        )
        for release_id, release in known.items()
    }

    def pointed_at(release_id: UUID | None) -> dict[str, Any] | None:
        """An alias target by name, so the panel never shows a bare uuid."""
        release = known.get(release_id) if release_id is not None else None
        if release is None:
            return None
        return {
            "id": str(release.id),
            "name": release.name,
            "semantic_version": release.semantic_version,
            **collections[release.id],
        }

    return {
        "total": total,
        "next_cursor": _newest_cursor(releases, limit, lambda r: r.created_at, lambda r: r.id),
        "items": [
            {
                "id": str(release.id),
                "name": release.name,
                "semantic_version": release.semantic_version,
                "status": release.status.value,
                "manifest_sha256": release.manifest_sha256,
                "published_at": release.published_at.isoformat() if release.published_at else None,
                "gate_results": release.gate_results,
                "projection_ready_profiles": list(release.projection_ready_profiles),
                "parent_release_id": (
                    str(release.parent_release_id) if release.parent_release_id else None
                ),
                **collections[release.id],
            }
            for release in releases
        ],
        "aliases": [
            {
                "alias": alias.alias,
                "release_id": str(alias.release_id) if alias.release_id else None,
                "previous_release_id": (
                    str(alias.previous_release_id) if alias.previous_release_id else None
                ),
                "release": pointed_at(alias.release_id),
                "previous_release": pointed_at(alias.previous_release_id),
            }
            for alias in aliases
        ],
    }


@router.get("/corpus-releases/{release_id}/changes")
async def release_changes(
    release_id: UUID, actor: CurrentActor, container: Container
) -> dict[str, Any]:
    """What a release adds, changes and drops against the release it follows."""
    return await ReleaseService(container.context).changes(actor, release_id=release_id)


@router.post(
    "/corpus-releases/{release_id}/validate",
    dependencies=[requires(InstallationCapability.PUBLISH_RELEASES)],
)
async def validate_release(
    release_id: UUID, actor: CurrentActor, container: Container
) -> dict[str, Any]:
    report = await ReleaseService(container.context).validate(actor, release_id=release_id)
    return {
        "passed": report.passed,
        "gates": report.gates,
        "failures": list(report.failures),
        "metrics": report.metrics,
    }


@router.post(
    "/corpus-releases/{release_id}/approve",
    status_code=202,
    dependencies=[requires(InstallationCapability.PUBLISH_RELEASES)],
)
async def approve_release(
    release_id: UUID,
    actor: CurrentActor,
    container: Container,
    evaluation_run_id: Annotated[UUID | None, Body(embed=True)] = None,
) -> dict[str, Any]:
    release, tasks = await ReleaseService(container.context).approve(
        actor, release_id=release_id, evaluation_run_id=evaluation_run_id
    )
    submitted = await container.orchestrator.submit_requests(
        tasks, workspace_id=actor.workspace_id, actor_id=actor.user_id
    )
    return {
        "release_id": str(release.id),
        "status": release.status.value,
        "indexing_tasks": [str(task.id) for task in submitted],
    }


@router.post(
    "/corpus-releases/{release_id}/reindex",
    status_code=202,
    dependencies=[requires(InstallationCapability.PUBLISH_RELEASES)],
)
async def reindex_release(
    release_id: UUID, actor: CurrentActor, container: Container
) -> dict[str, Any]:
    """Build an approved release's index again after its chunk-count check failed."""
    release, tasks = await ReleaseService(container.context).reindex(actor, release_id=release_id)
    submitted = await container.orchestrator.submit_requests(
        tasks, workspace_id=actor.workspace_id, actor_id=actor.user_id
    )
    return {
        "release_id": str(release.id),
        "status": release.status.value,
        "indexing_tasks": [str(task.id) for task in submitted],
    }


@router.delete(
    "/corpus-releases/{release_id}",
    status_code=204,
    dependencies=[requires(InstallationCapability.PUBLISH_RELEASES)],
)
async def delete_release(release_id: UUID, actor: CurrentActor, container: Container) -> Response:
    """Delete a draft or rejected release that nothing points at."""
    await ReleaseService(container.context).delete_draft(actor, release_id=release_id)
    return Response(status_code=204)


@router.post(
    "/corpus-releases/{release_id}/publish",
    dependencies=[requires(InstallationCapability.PUBLISH_RELEASES)],
)
async def publish_release(
    release_id: UUID,
    actor: CurrentActor,
    container: Container,
    alias: Annotated[str, Query()] = "current",
) -> dict[str, Any]:
    """Publish. Evaluation results never block it."""
    switched = await ReleaseService(container.context).publish(
        actor, release_id=release_id, alias=alias
    )
    return {
        "alias": switched.alias,
        "release_id": str(switched.release_id),
        "previous_release_id": (
            str(switched.previous_release_id) if switched.previous_release_id else None
        ),
    }


@router.post(
    "/corpus-releases/rollback",
    dependencies=[requires(InstallationCapability.PUBLISH_RELEASES)],
)
async def rollback_release(
    actor: CurrentActor,
    container: Container,
    alias: Annotated[str, Query()] = "current",
    reason: Annotated[str, Query()] = "operator_rollback",
) -> dict[str, Any]:
    switched = await ReleaseService(container.context).rollback(actor, alias=alias, reason=reason)
    return {"alias": switched.alias, "release_id": str(switched.release_id)}


@router.post(
    "/exports/{release_id}",
    dependencies=[requires(InstallationCapability.PRIVATE_EXPORT)],
)
async def build_export(
    release_id: UUID,
    actor: CurrentActor,
    container: Container,
    purpose: Annotated[str, Query()] = "internal_research",
) -> dict[str, Any]:
    from lab_assistant.application.export import validate_package

    package = await ExportService(container.context).build(
        actor, release_id=release_id, purpose=purpose
    )
    valid, problems = validate_package(package)
    return {
        "profile": package.manifest.profile,
        "valid": valid,
        "problems": list(problems),
        "row_counts": package.manifest.row_counts,
        "files": sorted(package.files),
    }


_EXPORT_TYPES = {
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".csv": "text/csv; charset=utf-8",
    ".json": "application/json",
    ".jsonl": "application/x-ndjson",
    ".md": "text/markdown; charset=utf-8",
    ".txt": "text/plain; charset=utf-8",
}


@router.get(
    "/exports/{release_id}/download",
    dependencies=[requires(InstallationCapability.PRIVATE_EXPORT)],
)
async def download_export(
    release_id: UUID,
    actor: CurrentActor,
    container: Container,
    file: Annotated[str | None, Query(max_length=300)] = None,
    purpose: Annotated[str, Query()] = "internal_research",
) -> Response:
    """The export package as a zip, or one file of it (`file=data/wide-form.xlsx`).

    Built on request rather than kept: the package is deterministic for a release,
    so rebuilding it gives the same bytes, and nothing an export contains has to
    be stored a second time. The same capability and policy checks as building it.
    """
    package = await ExportService(container.context).build(
        actor, release_id=release_id, purpose=purpose
    )
    stem = f"release-{str(release_id)[:8]}"
    if file is None:
        body, media, name = package.to_object_bytes(), "application/zip", f"{stem}.zip"
    else:
        if file not in package.files:
            raise NotFound(f"the export has no file {file!r}")
        suffix = "." + file.rsplit(".", 1)[-1] if "." in file else ""
        body = package.files[file]
        media = _EXPORT_TYPES.get(suffix, "application/octet-stream")
        name = f"{stem}-{file.rsplit('/', 1)[-1]}"
    return Response(
        content=body,
        media_type=media,
        headers={
            "Content-Disposition": f'attachment; filename="{name}"',
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


# ── analytics ───────────────────────────────────────────────────────────────
@router.get("/analytics/corpus")
async def corpus_stats(
    actor: CurrentActor,
    container: Container,
    release_id: Annotated[UUID | None, Query()] = None,
) -> dict[str, Any]:
    stats = await AnalyticsService(container.context).corpus_stats(actor, release_id=release_id)
    return {
        "release_id": str(stats.release_id),
        "release_name": stats.release_name,
        "release_version": stats.release_version,
        "published_at": stats.published_at,
        "works": stats.works,
        "renditions": stats.renditions,
        "claims": stats.claims,
        "chunks": stats.chunks,
        "withheld_by_policy": stats.withheld,
    }


@router.get("/analytics/temporal")
async def temporal(
    actor: CurrentActor,
    container: Container,
    release_id: Annotated[UUID | None, Query()] = None,
) -> dict[str, Any]:
    service = AnalyticsService(container.context)
    return {"items": await service.temporal(actor, release_id=release_id)}


@router.get("/analytics/journals")
async def journals(
    actor: CurrentActor,
    container: Container,
    release_id: Annotated[UUID | None, Query()] = None,
) -> dict[str, Any]:
    service = AnalyticsService(container.context)
    return {"items": await service.journals(actor, release_id=release_id)}


@router.get("/analytics/subject-terms")
async def subject_terms(
    actor: CurrentActor,
    container: Container,
    release_id: Annotated[UUID | None, Query()] = None,
) -> dict[str, Any]:
    return {
        "items": await AnalyticsService(container.context).subject_terms(
            actor, release_id=release_id
        )
    }


@router.get("/analytics/sources")
async def sources(
    actor: CurrentActor,
    container: Container,
    release_id: Annotated[UUID | None, Query()] = None,
) -> dict[str, Any]:
    service = AnalyticsService(container.context)
    return {"items": await service.sources(actor, release_id=release_id)}


# ── evaluation ──────────────────────────────────────────────────────────────
@router.get("/evaluation/benchmarks")
async def list_benchmarks(actor: CurrentActor, container: Container) -> dict[str, Any]:
    rows = await EvaluationService(container.context).list_benchmarks(actor)
    return {"items": [benchmark_json(row) for row in rows]}


@router.get("/evaluation/metrics")
async def evaluation_metrics(actor: CurrentActor, container: Container) -> dict[str, Any]:
    """What a benchmark's thresholds can name, by kind, on this installation.

    ``retrieval_k`` is how many passages Ask gives the model, the depth
    ``recall@k`` and ``ndcg@k`` are reported at; a threshold may name any other
    depth too (``recall@5``), and a run measures it there.
    """
    from lab_assistant.evaluation.runner import THRESHOLD_METRICS
    from lab_assistant.evaluation.service import require_benchmark_reader

    require_benchmark_reader(actor)
    k = container.context.settings.retrieval_final_top_k
    return {
        "retrieval_k": k,
        "by_kind": {
            kind: ([f"recall@{k}", f"ndcg@{k}"] if kind == "retrieval" else []) + list(names)
            for kind, names in THRESHOLD_METRICS.items()
        },
    }


@router.get("/evaluation/feedback")
async def evaluation_feedback(
    actor: CurrentActor,
    container: Container,
    not_useful: Annotated[bool, Query(description="only answers rated not useful")] = False,
    limit: Annotated[int, Query(ge=1, le=50)] = 20,
    after: Annotated[str | None, Query(description="next_cursor from the previous page")] = None,
) -> dict[str, Any]:
    """Ask answers members rated, newest first, with the question each answered.

    Rating an answer shares it with evaluators; each read is audited.
    """
    items = await EvaluationService(container.context).list_feedback(
        actor, limit=limit, before=_history_cursor(after), not_useful_only=not_useful
    )
    last = items[-1] if len(items) == limit else None
    return {
        "items": items,
        "next_cursor": f"{last['created_at']}|{last['id']}" if last else None,
    }


@router.get("/evaluation/papers")
async def find_evaluation_papers(
    actor: CurrentActor,
    container: Container,
    q: Annotated[
        str, Query(max_length=300, description="title words, or a DOI, PMID or PMCID")
    ] = "",
    ref: Annotated[
        list[str] | None,
        Query(description="relevant entries a case already has, to describe; repeatable"),
    ] = None,
    limit: Annotated[int, Query(ge=1, le=50)] = 20,
) -> dict[str, Any]:
    """Papers to name in a benchmark case, found by title or identifier."""
    items = await EvaluationService(container.context).find_papers(
        actor, query=q, refs=tuple(ref or ()), limit=limit
    )
    return {"items": items}


@router.post(
    "/evaluation/benchmarks",
    status_code=201,
    dependencies=[requires(InstallationCapability.PUBLISH_RELEASES)],
)
async def register_benchmark(
    actor: CurrentActor,
    container: Container,
    response: Response,
    definition: Annotated[dict[str, Any], Body()],
) -> dict[str, Any]:
    """Register a benchmark version. The body is the benchmark file itself."""
    row, created = await EvaluationService(container.context).register_benchmark(actor, definition)
    if not created:
        # Identical content registered again: nothing changed, nothing to create.
        response.status_code = 200
    return {**benchmark_json(row), "created": created}


@router.get("/evaluation/benchmarks/{benchmark_id}/{version}")
async def get_benchmark(
    benchmark_id: str, version: str, actor: CurrentActor, container: Container
) -> dict[str, Any]:
    row = await EvaluationService(container.context).get_benchmark(
        actor, benchmark_id=benchmark_id, version=version
    )
    return benchmark_json(row, include_definition=True)


@router.delete(
    "/evaluation/benchmarks/{benchmark_id}/{version}",
    status_code=204,
    dependencies=[requires(InstallationCapability.PUBLISH_RELEASES)],
)
async def delete_benchmark(
    benchmark_id: str, version: str, actor: CurrentActor, container: Container
) -> Response:
    """Delete a benchmark version no run used and no release gate requires."""
    await EvaluationWorkbench(container.context).delete_benchmark(
        actor, benchmark_id=benchmark_id, version=version
    )
    return Response(status_code=204)


@router.get("/evaluation/runs")
async def list_evaluation_runs(
    actor: CurrentActor,
    container: Container,
    release_id: Annotated[UUID | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 50,
    after: Annotated[str | None, Query()] = None,
) -> dict[str, Any]:
    """Evaluation runs, newest first, a page at a time."""
    rows, total = await EvaluationService(container.context).list_runs(
        actor, release_id=release_id, limit=limit, before=_history_cursor(after)
    )
    return {
        "items": [run_json(row) for row in rows],
        "total": total,
        "next_cursor": _newest_cursor(
            rows, limit, lambda row: row.get("created_at"), lambda row: row["id"]
        ),
    }


@router.post(
    "/evaluation/runs",
    status_code=202,
    dependencies=[requires(InstallationCapability.PUBLISH_RELEASES)],
)
async def request_evaluation_run(
    body: EvaluationRunRequest, actor: CurrentActor, container: Container
) -> dict[str, Any]:
    """Queue a run. The evaluation worker completes it; poll the run for the result."""
    run = await EvaluationService(container.context, container.orchestrator).request_run(
        actor, benchmark_id=body.benchmark_id, version=body.version, release_id=body.release_id
    )
    return run_json(run)


@router.get("/evaluation/runs/{run_id}")
async def get_evaluation_run(
    run_id: UUID, actor: CurrentActor, container: Container
) -> dict[str, Any]:
    run = await EvaluationService(container.context).get_run(actor, run_id=run_id)
    return run_json(run, include_cases=True)


@router.post(
    "/evaluation/runs/{run_id}/cancel",
    dependencies=[requires(InstallationCapability.PUBLISH_RELEASES)],
)
async def cancel_evaluation_run(
    run_id: UUID, actor: CurrentActor, container: Container
) -> dict[str, Any]:
    run = await EvaluationWorkbench(container.context).cancel_run(actor, run_id=run_id)
    return run_json(run)


@router.delete(
    "/evaluation/runs/{run_id}",
    status_code=204,
    dependencies=[requires(InstallationCapability.PUBLISH_RELEASES)],
)
async def delete_evaluation_run(
    run_id: UUID, actor: CurrentActor, container: Container
) -> Response:
    """Delete a failed or cancelled run that no release or reviewer used."""
    await EvaluationWorkbench(container.context).delete_run(actor, run_id=run_id)
    return Response(status_code=204)


@router.get("/evaluation/compare")
async def compare_evaluation_runs(
    actor: CurrentActor,
    container: Container,
    base: Annotated[UUID, Query()],
    candidate: Annotated[UUID, Query()],
) -> dict[str, Any]:
    return await EvaluationWorkbench(container.context).compare_runs(
        actor, base_id=base, candidate_id=candidate
    )


class ReviewAssignmentRequest(BaseModel):
    reviewer_ids: list[UUID] = Field(min_length=1, max_length=50)
    sample_size: int = Field(default=10, ge=1, le=200)


class ReviewSubmission(BaseModel):
    scores: dict[str, int]
    flags: list[str] = Field(default_factory=list)
    reviewer_confidence: int | None = Field(default=None, ge=1, le=5)
    comment: str | None = Field(default=None, max_length=5000)
    suggested_answer: str | None = Field(default=None, max_length=20000)


@router.post(
    "/evaluation/runs/{run_id}/reviews",
    status_code=201,
    dependencies=[requires(InstallationCapability.PUBLISH_RELEASES)],
)
async def assign_evaluation_reviews(
    run_id: UUID,
    actor: CurrentActor,
    container: Container,
    payload: ReviewAssignmentRequest = Body(...),
) -> dict[str, Any]:
    created = await EvaluationWorkbench(container.context).assign_reviews(
        actor, run_id=run_id, reviewer_ids=payload.reviewer_ids, sample_size=payload.sample_size
    )
    return {"items": [review_json(row) for row in created]}


@router.get("/evaluation/runs/{run_id}/reviews")
async def list_evaluation_reviews(
    run_id: UUID, actor: CurrentActor, container: Container
) -> dict[str, Any]:
    return await EvaluationWorkbench(container.context).run_reviews(actor, run_id=run_id)


@router.get("/evaluation/reviewers")
async def evaluation_reviewers(actor: CurrentActor, container: Container) -> dict[str, Any]:
    """Members who may grade answers. Names only: the member list itself is admin's."""
    actor.require(Capability.RUN_EVALUATION)
    async with container.context.uow_factory() as uow:
        memberships = await uow.workspaces.list_memberships(actor.workspace_id)
        items = []
        for membership in memberships:
            if not membership.has(Capability.REVIEW_CLAIMS):
                continue
            user = await uow.users.get(membership.user_id)
            if user is not None:
                items.append(
                    {
                        "user_id": str(user.id),
                        "email": user.email_display,
                        "full_name": user.full_name,
                        "role": membership.role.value,
                    }
                )
    return {"items": sorted(items, key=lambda item: item["email"])}


@router.get("/evaluation/reviews/mine")
async def my_evaluation_reviews(
    actor: CurrentActor,
    container: Container,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    after: Annotated[str | None, Query()] = None,
) -> dict[str, Any]:
    """The caller's answer reviews, unfinished first, a page at a time."""
    items, next_cursor, total, to_do = await EvaluationWorkbench(container.context).my_reviews(
        actor, limit=limit, after=after
    )
    return {
        "items": items,
        "total": total,
        "to_do": to_do,
        "next_cursor": next_cursor,
        "scores": list(REVIEW_SCORES),
        "flags": list(REVIEW_FLAGS),
    }


@router.put(
    "/evaluation/reviews/{review_id}",
    dependencies=[requires(InstallationCapability.PUBLISH_RELEASES)],
)
async def submit_evaluation_review(
    review_id: UUID,
    actor: CurrentActor,
    container: Container,
    payload: ReviewSubmission = Body(...),
) -> dict[str, Any]:
    return await EvaluationWorkbench(container.context).submit_review(
        actor,
        review_id=review_id,
        scores=payload.scores,
        flags=payload.flags,
        reviewer_confidence=payload.reviewer_confidence,
        comment=payload.comment,
        suggested_answer=payload.suggested_answer,
    )


# ── operations ──────────────────────────────────────────────────────────────
@router.get("/operations/tasks")
async def task_snapshot(actor: CurrentActor, container: Container) -> dict[str, Any]:
    actor.require(Capability.VIEW_OPERATIONS)
    return await container.orchestrator.queue_snapshot(workspace_id=actor.workspace_id)


@router.get("/operations/running")
async def running_tasks(actor: CurrentActor, container: Container) -> dict[str, Any]:
    """What each worker is doing now, and each stage's running, waiting and limit."""
    actor.require(Capability.VIEW_OPERATIONS)
    return await TaskActivityService(container.context).snapshot(workspace_id=actor.workspace_id)


@router.get("/operations/queue")
async def task_queue(
    actor: CurrentActor,
    container: Container,
    queue: Annotated[TaskQueue, Query()],
    stage: Annotated[StageName | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    after: Annotated[str | None, Query()] = None,
    q: Annotated[str | None, Query(max_length=200)] = None,
) -> dict[str, Any]:
    """One page of waiting, awaiting-a-person or dead-lettered tasks, oldest first.

    ``q`` keeps tasks holding every word in their id, stage, state, needed action,
    last error, inputs, or times (``YYYY-MM-DD HH:MM`` in UTC).
    """
    actor.require(Capability.VIEW_OPERATIONS)
    return await container.orchestrator.page_queue(
        workspace_id=actor.workspace_id,
        queue=queue,
        stage=stage.value if stage else None,
        limit=limit,
        after=_history_cursor(after),
        words=(q or "").split(),
    )


@router.post(
    "/operations/tasks/{task_id}/retry",
    dependencies=[requires(InstallationCapability.RUN_WORKERS)],
)
async def retry_task(task_id: UUID, actor: CurrentActor, container: Container) -> dict[str, Any]:
    actor.require(Capability.VIEW_OPERATIONS)
    task = await container.orchestrator.retry_dead_letter(
        workspace_id=actor.workspace_id, task_id=task_id
    )
    return {"task_id": str(task.id), "state": task.state.value}


@router.get("/audit-events")
async def audit_events(
    actor: CurrentActor,
    container: Container,
    limit: Annotated[int, Query(ge=1, le=500)] = 50,
    after: Annotated[str | None, Query()] = None,
    action: Annotated[list[AuditAction] | None, Query()] = None,
    q: Annotated[str | None, Query(max_length=200)] = None,
) -> dict[str, Any]:
    """The audit trail, newest first, a page at a time.

    ``q`` keeps events whose action, actor type, subject, reason or metadata hold
    every word, case-insensitively; ``action`` keeps those actions only.
    """
    actor.require(Capability.VIEW_OPERATIONS)
    ws = actor.workspace_id
    actions = [a.value for a in action] if action else None
    words = (q or "").split()
    async with container.context.uow_factory() as uow:
        events = await uow.audit.page_events(
            ws, actions=actions, words=words, limit=limit, before=_history_cursor(after)
        )
        total = await uow.audit.count_events(ws, actions=actions, words=words)
        by_action = await uow.audit.count_events_by_action(ws)
    last = events[-1] if len(events) == limit else None
    return {
        "items": [
            {
                "id": str(event.id),
                "occurred_at": event.occurred_at.isoformat(),
                "actor_type": event.actor_type.value,
                "action": event.action.value,
                "subject_type": event.subject_type,
                "subject_id": str(event.subject_id) if event.subject_id else None,
                "reason_code": event.reason_code,
                "metadata": event.metadata,
                "integrity_hash": event.integrity_hash,
            }
            for event in events
        ],
        "total": total,
        "next_cursor": f"{last.occurred_at.isoformat()}|{last.id}" if last else None,
        "action_counts": by_action,
    }


@router.post(
    "/refresh/retractions",
    dependencies=[requires(InstallationCapability.PUBLISH_RELEASES)],
)
async def record_retraction(
    actor: CurrentActor,
    container: Container,
    work_id: Annotated[UUID, Body()],
    reason_code: Annotated[str, Body()] = "source_retraction_feed",
) -> dict[str, Any]:
    plan = await RefreshService(container.context).record_retraction(
        actor, work_id=work_id, reason_code=reason_code
    )
    return plan.as_dict()


# ── helpers ─────────────────────────────────────────────────────────────────
def _sse(event: str, data: Any) -> str:
    """One server-sent event. Each line of the payload is its own ``data:`` line.

    A blank line ends an event, so a token holding a line break, which an answer
    in Markdown has at every paragraph, cannot be written as one ``data:`` line:
    the client would end the event there and drop the rest. Split, the client
    joins the lines back with the breaks between them, as the format defines.
    """
    payload = data if isinstance(data, str) else json.dumps(data, default=str)
    lines = payload.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    return f"event: {event}\n" + "".join(f"data: {line}\n" for line in lines) + "\n"


def _member_json(
    view: MemberView, usage: UsageTotals | None, container: ApiContainer
) -> dict[str, Any]:
    membership, user = view.membership, view.user
    totals = usage or UsageTotals()
    limit, custom = UsageService(container.context).limit_for(membership)
    return {
        "user_id": str(user.id),
        "email": user.email_display,
        "full_name": user.full_name,
        "role": membership.role_key,
        #: Where their capabilities come from. The same as ``role`` unless they
        #: are in a role this workspace defined, which is based on one.
        "base_role": membership.role.value,
        "status": membership.status.value,
        "extra_capabilities": sorted(c.value for c in membership.extra_capabilities),
        "capabilities": sorted(c.value for c in membership.capabilities()),
        "accepted_at": membership.accepted_at.isoformat() if membership.accepted_at else None,
        "last_login_at": user.last_login_at.isoformat() if user.last_login_at else None,
        "account_active": user.is_active,
        "token_limit": limit,
        "custom_token_limit": custom,
        "usage": {
            "sessions": totals.sessions,
            "questions": totals.questions,
            "answers": totals.answers,
            "input_tokens": totals.input_tokens,
            "output_tokens": totals.output_tokens,
            "total_tokens": totals.total_tokens,
            "last_active_at": totals.last_active_at.isoformat() if totals.last_active_at else None,
            "avg_latency_ms": totals.avg_latency_ms,
        },
        "limit_reached": totals.total_tokens >= limit,
    }


def _session_json(session) -> dict[str, Any]:
    return {
        "id": str(session.id),
        "title": session.title,
        "pinned_release_id": (
            str(session.pinned_release_id) if session.pinned_release_id else None
        ),
        "created_at": session.created_at.isoformat() if session.created_at else None,
        "updated_at": session.updated_at.isoformat() if session.updated_at else None,
    }


def _message_json(message, described: dict[str, Any] | None = None) -> dict[str, Any]:
    """A message; with ``described`` (`ChatService.describe_answers`), its sources."""
    described = described or {}
    return {
        "sources": described.get("sources", []),
        "release_label": described.get("release_label"),
        "id": str(message.id),
        "role": message.role.value,
        "content": message.content,
        "created_at": message.created_at.isoformat() if message.created_at else None,
        "release_id": str(message.release_id) if message.release_id else None,
        "model": message.llm_model,
        "latency_ms": message.latency_ms,
        "citation_validation_passed": message.citation_validation_passed,
        "unsupported_handles": list(message.unsupported_citation_handles),
        "citations": [
            {
                "handle": citation.handle,
                "status": citation.status.value,
                "work_id": str(citation.work_id) if citation.work_id else None,
                "display_label": citation.display_label,
                "evidence_span_id": (
                    str(citation.evidence_span_id) if citation.evidence_span_id else None
                ),
            }
            for citation in message.citations
        ],
    }
