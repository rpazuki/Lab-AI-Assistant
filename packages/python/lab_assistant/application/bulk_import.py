"""Import many PDFs at once into the acquisitions waiting for them.

The predecessor had upload folders. Here a batch of files is matched to the
acquisition plans that are waiting for a person (status ``assisted`` or
``failed``), and each match goes through exactly the path a single assisted
upload takes: the same rights decision, integrity and malware checks, identity
check, and parse task. A batch is a convenience, not a second, looser door.

Matching is by strong identifier only — DOI, PMID or PMCID — and never by
title. Identifiers are looked for, in order:

1. the file name (``10.1234_abcd.pdf``, ``PMID12345678.pdf``, ``PMC9876543.pdf``);
2. the PDF's document metadata and its **first page**.

Only the first page is read, deliberately: the reference list of any paper is
full of other papers' DOIs, and a match on one of those would attach the wrong
document to a work. A file whose identifiers point at more than one waiting
plan is reported as ambiguous and left for a person, never guessed.

A file can instead arrive with the DOI it was fetched for, from the record the
fetching tool kept (``lab acquisition import-ledger``). Then that DOI is matched
on and the file is not read for one. It still proves nothing about the bytes:
the identity check reads the file itself, exactly as for any other upload.
"""

from __future__ import annotations

import io
import logging
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any
from uuid import UUID

from lab_assistant.application.acquisition import AcquisitionService
from lab_assistant.application.context import ActorContext, ServiceContext
from lab_assistant.contracts.errors import LabAssistantError, ValidationFailure
from lab_assistant.domain.assets import is_archive_only
from lab_assistant.domain.identity import IdentifierScheme, normalise_identifier
from lab_assistant.domain.workspace import Capability
from lab_assistant.policy.rights import is_licensed_access

__all__ = [
    "BulkFile",
    "BulkImportService",
    "FileOutcome",
    "FileResult",
    "identifiers_in_name",
    "identifiers_in_text",
]

_log = logging.getLogger(__name__)

#: Plans a person is expected to complete.
WAITING_PLAN_STATES = frozenset({"assisted", "failed"})

#: What an archived file's row says: why it was stored and not parsed.
ARCHIVED_DETAIL = (
    "a licensed copy: archived, and not parsed, searched or sent to a model (ADR-0031)"
)

#: The most files one batch takes. A folder bigger than this is several batches,
#: so one bad file never holds hundreds of good ones hostage in one request.
MAX_FILES = 200
MAX_FILE_BYTES = 100 * 1024 * 1024

_DOI = re.compile(r"\b(10\.\d{4,9}/[^\s\"<>{}|\\^`\[\]]+)", re.IGNORECASE)
_PMID = re.compile(r"\bPMID[\s:_-]*(\d{4,9})\b", re.IGNORECASE)
_PMCID = re.compile(r"\b(PMC\d{4,9})\b", re.IGNORECASE)
_TRAILING = ".,;:)]}'\""


class FileOutcome(StrEnum):
    IMPORTED = "imported"
    #: The upload was accepted but scanning did not pass; a steward must resolve it.
    BLOCKED = "blocked"
    #: Matched and stored as a licensed copy: archived, and not parsed (ADR-0031).
    ARCHIVED = "archived"
    UNMATCHED = "unmatched"
    AMBIGUOUS = "ambiguous"
    #: Matched and refused by a check (rights, integrity, identity, size, type).
    REJECTED = "rejected"
    #: Matched, and would be imported; only reported by a dry run.
    MATCHED = "matched"
    #: The server failed on this file, not a check: nothing was stored for it,
    #: and the rest of the batch went on.
    FAILED = "failed"


@dataclass(frozen=True, slots=True)
class BulkFile:
    filename: str
    content: bytes
    media_type: str | None = None
    #: The DOIs the fetching tool's own record says this file is. When given,
    #: they are matched on in place of the file name and first page.
    dois: tuple[str, ...] = ()
    #: The licence the place the file came from declared, if anyone recorded it.
    licence_expression: str | None = None
    #: Where the file came from, kept with the asset as its provenance.
    source: Mapping[str, Any] | None = None


@dataclass(slots=True)
class FileResult:
    filename: str
    outcome: FileOutcome
    identifiers: list[str] = field(default_factory=list)
    plan_id: UUID | None = None
    work_id: UUID | None = None
    asset_id: UUID | None = None
    parse_task_id: UUID | None = None
    detail: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "filename": self.filename,
            "outcome": self.outcome.value,
            "identifiers": self.identifiers,
            "plan_id": str(self.plan_id) if self.plan_id else None,
            "work_id": str(self.work_id) if self.work_id else None,
            "asset_id": str(self.asset_id) if self.asset_id else None,
            "parse_task_id": str(self.parse_task_id) if self.parse_task_id else None,
            "detail": self.detail,
        }


def _keys(scheme: IdentifierScheme, values: Sequence[str]) -> list[str]:
    keys: list[str] = []
    for value in values:
        try:
            key = f"{scheme.value}:{normalise_identifier(scheme, value.rstrip(_TRAILING))}"
        except ValueError:
            continue
        if key not in keys:
            keys.append(key)
    return keys


def identifiers_in_text(text: str) -> list[str]:
    """Identifier keys (``doi:…``, ``pmid:…``, ``pmcid:…``) found in a text."""
    return [
        *_keys(IdentifierScheme.DOI, _DOI.findall(text)),
        *_keys(IdentifierScheme.PMID, _PMID.findall(text)),
        *_keys(IdentifierScheme.PMCID, _PMCID.findall(text)),
    ]


def identifiers_in_name(filename: str) -> list[str]:
    """Identifier keys in a file name.

    A DOI cannot contain ``/`` in a file name, so the usual substitutes (``_`` or
    ``%2F`` after the registrant prefix) are read back as the slash.
    """
    stem = filename.rsplit("/", 1)[-1]
    stem = re.sub(r"\.pdf$", "", stem, flags=re.IGNORECASE).replace("%2F", "/").replace("%2f", "/")
    doi = re.match(r"^(?:doi[_:\s-]*)?(10\.\d{4,9})[_/](.+)$", stem, re.IGNORECASE)
    keys = _keys(IdentifierScheme.DOI, [f"{doi.group(1)}/{doi.group(2)}"]) if doi else []
    bare_pmid = re.fullmatch(r"(?:pmid[_:\s-]*)?(\d{6,9})", stem, re.IGNORECASE)
    keys += _keys(IdentifierScheme.PMID, [bare_pmid.group(1)] if bare_pmid else [])
    keys += _keys(IdentifierScheme.PMCID, _PMCID.findall(stem))
    return keys


def _first_page_identifiers(content: bytes) -> list[str]:
    """Identifiers in the PDF's metadata and first page. Empty if unreadable."""
    try:
        from pypdf import PdfReader
    except ModuleNotFoundError:  # pragma: no cover - the parsers extra is absent
        return []
    try:
        reader = PdfReader(io.BytesIO(content))
        metadata: Any = reader.metadata or {}
        texts = [str(value) for value in metadata.values() if isinstance(value, str)]
        if reader.pages:
            texts.append(reader.pages[0].extract_text() or "")
    except Exception:
        # A file pypdf cannot open still gets its name read, and the upload checks
        # report what is wrong with it if it matches.
        return []
    return identifiers_in_text("\n".join(texts))


class BulkImportService:
    def __init__(self, context: ServiceContext, orchestrator: Any | None = None) -> None:
        self._context = context
        self._orchestrator = orchestrator

    async def waiting_plans(self, actor: ActorContext) -> dict[str, list[tuple[UUID, UUID, UUID]]]:
        """Identifier key -> [(plan id, work id, manifestation id)] for waiting plans."""
        waiting, _ = await self._plan_index(actor)
        return waiting

    async def _plan_index(
        self, actor: ActorContext
    ) -> tuple[dict[str, list[tuple[UUID, UUID, UUID]]], dict[str, str]]:
        """Waiting plans by identifier key, and the status of every other plan's keys.

        The second is only for the report: a file whose paper is already acquired
        and one whose paper this workspace has never heard of are both unmatched,
        and a person deciding what to do next needs to know which.
        """
        waiting: dict[str, list[tuple[UUID, UUID, UUID]]] = {}
        settled: dict[str, str] = {}
        async with self._context.uow_factory() as uow:
            plans = await uow.assets.list_plans(actor.workspace_id)
            for plan in plans:
                is_waiting = plan.status in WAITING_PLAN_STATES and bool(plan.manifestation_ids)
                for identifier in await uow.works.list_identifiers(
                    actor.workspace_id, plan.work_id
                ):
                    if identifier.scheme not in (
                        IdentifierScheme.DOI,
                        IdentifierScheme.PMID,
                        IdentifierScheme.PMCID,
                    ):
                        continue
                    key = f"{identifier.scheme.value}:{identifier.value_normalized}"
                    if not is_waiting:
                        if plan.status not in WAITING_PLAN_STATES:
                            settled.setdefault(key, plan.status)
                        continue
                    entry = (plan.id, plan.work_id, plan.manifestation_ids[0])
                    if entry not in waiting.setdefault(key, []):
                        waiting[key].append(entry)
        return waiting, settled

    async def run(
        self,
        actor: ActorContext,
        *,
        files: Sequence[BulkFile],
        access_basis: str,
        attestation: str,
        dry_run: bool = False,
    ) -> list[FileResult]:
        """Match each file and, unless ``dry_run``, import every unambiguous match."""
        actor.require(Capability.UPLOAD_ASSET)
        if not files:
            raise ValidationFailure("no files were given")
        if len(files) > MAX_FILES:
            raise ValidationFailure(f"at most {MAX_FILES} files per batch; split the folder")
        if not dry_run and not attestation.strip():
            raise ValidationFailure("an attestation is required to import")
        index, settled = await self._plan_index(actor)
        claimed: set[UUID] = set()
        results: list[FileResult] = []
        for item in files:
            try:
                result = await self._one(
                    actor,
                    item,
                    index=index,
                    settled=settled,
                    claimed=claimed,
                    access_basis=access_basis,
                    attestation=attestation,
                    dry_run=dry_run,
                )
            except Exception as exc:  # one file's fault must not sink the batch
                # Before this, an unexpected error on one file failed the whole
                # request with no word of which file. The checks' own refusals are
                # `rejected` already; this is everything else, logged in full.
                _log.error(
                    "bulk import: %s failed (%s)",
                    item.filename,
                    type(exc).__name__,
                    exc_info=exc,
                )
                result = FileResult(
                    item.filename,
                    FileOutcome.FAILED,
                    detail=(
                        f"the server failed on this file ({type(exc).__name__}); nothing was "
                        "stored for it. The API log has the details: try it again on its own, "
                        "or upload it to its acquisition by hand"
                    ),
                )
            results.append(result)
        return results

    async def _one(
        self,
        actor: ActorContext,
        item: BulkFile,
        *,
        index: dict[str, list[tuple[UUID, UUID, UUID]]],
        settled: dict[str, str],
        claimed: set[UUID],
        access_basis: str,
        attestation: str,
        dry_run: bool,
    ) -> FileResult:
        if len(item.content) > MAX_FILE_BYTES:
            return FileResult(item.filename, FileOutcome.REJECTED, detail="larger than 100 MB")
        if item.dois:
            # The fetcher's record says which paper this is; reading the file for
            # an identifier could only find a weaker answer to the same question.
            keys = _keys(IdentifierScheme.DOI, item.dois)
            matches = {entry for key in keys for entry in index.get(key, [])}
        else:
            keys = identifiers_in_name(item.filename)
            matches = {entry for key in keys for entry in index.get(key, [])}
            if not matches:
                # Only opened when the name says nothing useful: reading every PDF of
                # a large batch is the slow part, and a name match is the stronger
                # signal.
                keys = [
                    *keys,
                    *(k for k in _first_page_identifiers(item.content) if k not in keys),
                ]
                matches = {entry for key in keys for entry in index.get(key, [])}
        if not matches:
            status = next((settled[key] for key in keys if key in settled), None)
            return FileResult(
                item.filename,
                FileOutcome.UNMATCHED,
                identifiers=keys,
                detail=(
                    f"its acquisition is {status}, not waiting for a file"
                    if status
                    else "no waiting acquisition has these identifiers"
                    if keys
                    else "no DOI, PMID or PMCID in the file name or first page"
                ),
            )
        plans = {plan_id for plan_id, _, _ in matches}
        if len(plans) > 1:
            return FileResult(
                item.filename,
                FileOutcome.AMBIGUOUS,
                identifiers=keys,
                detail=f"matches {len(plans)} waiting acquisitions; assign it by hand",
            )
        plan_id, work_id, manifestation_id = next(iter(matches))
        if plan_id in claimed:
            return FileResult(
                item.filename,
                FileOutcome.AMBIGUOUS,
                identifiers=keys,
                plan_id=plan_id,
                work_id=work_id,
                detail="another file in this batch already matched the same acquisition",
            )
        claimed.add(plan_id)
        if dry_run:
            return FileResult(
                item.filename,
                FileOutcome.MATCHED,
                identifiers=keys,
                plan_id=plan_id,
                work_id=work_id,
                detail=ARCHIVED_DETAIL if is_licensed_access(access_basis) else None,
            )
        try:
            asset = await AcquisitionService(self._context).register_assisted_upload(
                actor,
                plan_id=plan_id,
                manifestation_id=manifestation_id,
                content=item.content,
                filename=item.filename,
                access_basis=access_basis,
                attestation=attestation,
                declared_media_type=item.media_type or "application/pdf",
                licence_expression=item.licence_expression,
                source=item.source,
            )
        except LabAssistantError as exc:
            return FileResult(
                item.filename,
                FileOutcome.REJECTED,
                identifiers=keys,
                plan_id=plan_id,
                work_id=work_id,
                detail=exc.detail,
            )
        blocked, task_id = await self._queue_parse(actor, asset)
        archived = is_archive_only(asset)
        return FileResult(
            item.filename,
            FileOutcome.BLOCKED
            if blocked
            else FileOutcome.ARCHIVED
            if archived
            else FileOutcome.IMPORTED,
            identifiers=keys,
            plan_id=plan_id,
            work_id=work_id,
            asset_id=asset.id,
            parse_task_id=task_id,
            detail=f"scanning did not pass ({asset.malware_scan_status.value}); a steward must "
            "resolve this before the document is used"
            if blocked
            else ARCHIVED_DETAIL
            if archived
            else None,
        )

    async def _queue_parse(self, actor: ActorContext, asset: Any) -> tuple[bool, UUID | None]:
        """Queue parsing exactly when the single-upload route would.

        Returns whether scanning blocked the file, and the parse task if one was
        queued (none without an orchestrator, as in a dry service test).
        """
        from lab_assistant.contracts.stage import StageName
        from lab_assistant.domain.assets import MalwareScanStatus

        scan_required = self._context.settings.malware_scan_required_for_uploads
        if asset.malware_scan_status is not MalwareScanStatus.PASSED and scan_required:
            return True, None
        if self._orchestrator is None or is_archive_only(asset):
            # An archived copy is kept, not read.
            return False, None
        task = await self._orchestrator.submit(
            workspace_id=actor.workspace_id,
            actor_id=actor.user_id,
            stage=StageName.PARSING,
            inputs={"asset_id": str(asset.id)},
        )
        return False, task.id
