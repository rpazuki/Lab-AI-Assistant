"""The acquisition queue as a spreadsheet, for fetching papers by hand.

What no route could fetch is downloaded by a person, from a library, a
publisher's site or the author. This lists the plans a search of the queue
finds, every page of them, with the links a person opens to look for each paper:
one CSV, or a zip of CSVs of at most :data:`ROWS_PER_FILE` rows, so the work
can be shared out or done a batch at a time.

The same rows also come away from the fetch report, where a figure that cuts
across statuses — what Ask can use, what a press of Fetch would move, one
publisher's papers — picks its plans with the very rule it was counted by
(:class:`~lab_assistant.application.fetch_report.ReportGroup`), not with a second
rule written to match.

The ``plan_id`` column ties each row back to its plan, so a copy found this way
is uploaded against the right paper. Cells are formula-escaped like any export:
a title comes from untrusted metadata.
"""

from __future__ import annotations

import csv
import io
import zipfile
from collections.abc import Callable, Iterable, Sequence
from typing import Any
from uuid import UUID

from lab_assistant.application.context import ActorContext, ServiceContext
from lab_assistant.application.export import escape_spreadsheet_cell
from lab_assistant.application.fetch_report import ReportGroup, status_order
from lab_assistant.application.ports import UnitOfWork
from lab_assistant.contracts.connector import DOI_SCHEMES
from lab_assistant.domain.assets import AcquisitionAttempt, AcquisitionPlan
from lab_assistant.domain.review import CandidateFilter
from lab_assistant.domain.workspace import Capability

__all__ = ["COLUMNS", "ROWS_PER_FILE", "AcquisitionExportService", "rows_csv", "rows_zip"]

#: The most rows in one file of the zip.
ROWS_PER_FILE = 100

#: Plans read from the database at a time.
_BATCH = 500

COLUMNS = (
    "title",
    "first_author",
    "year",
    "journal",
    "doi",
    "pmid",
    "pmcid",
    "arxiv",
    #: The link to start from: the DOI's, else PubMed Central's, PubMed's or arXiv's.
    "url",
    "doi_url",
    "pmc_url",
    "pubmed_url",
    "status",
    "last_outcome",
    #: Where the last fetch looked, query string removed: often the PDF itself.
    "last_tried_url",
    "licence",
    "plan_id",
    "work_id",
)


def _links(identifiers: dict[str, str]) -> dict[str, str]:
    doi, pmcid, pmid, arxiv = (identifiers.get(k, "") for k in ("doi", "pmcid", "pmid", "arxiv"))
    links = {
        "doi_url": f"https://doi.org/{doi}" if doi else "",
        "pmc_url": f"https://www.ncbi.nlm.nih.gov/pmc/articles/{pmcid}/" if pmcid else "",
        "pubmed_url": f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/" if pmid else "",
    }
    arxiv_url = f"https://arxiv.org/abs/{arxiv}" if arxiv else ""
    links["url"] = links["doi_url"] or links["pmc_url"] or links["pubmed_url"] or arxiv_url
    return links


def _latest(attempts: Sequence[AcquisitionAttempt]) -> AcquisitionAttempt | None:
    """The latest attempt, ordered as the queue's "last answer" filter orders them."""
    if not attempts:
        return None
    return max(
        attempts,
        key=lambda a: (a.requested_at is not None, a.requested_at, a.attempt_number),
    )


def rows_csv(rows: Iterable[dict[str, Any]]) -> bytes:
    """One CSV with a header, formula-escaped, with a byte-order mark for Excel."""
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\r\n")
    writer.writerow(COLUMNS)
    for row in rows:
        writer.writerow([escape_spreadsheet_cell(row.get(column)) for column in COLUMNS])
    return ("﻿" + buffer.getvalue()).encode("utf-8")


def rows_zip(rows: Sequence[dict[str, Any]], stem: str, per_file: int = ROWS_PER_FILE) -> bytes:
    """CSVs of at most ``per_file`` rows each, every one with its header, zipped.

    The files are numbered in the queue's order with enough digits to sort as
    names: ``stem-001.csv``, ``stem-002.csv``. No rows is one file with a header.
    """
    batches = [rows[start : start + per_file] for start in range(0, len(rows), per_file)] or [[]]
    width = max(3, len(str(len(batches))))
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for number, batch in enumerate(batches, start=1):
            archive.writestr(f"{stem}-{number:0{width}d}.csv", rows_csv(batch))
    return buffer.getvalue()


class AcquisitionExportService:
    def __init__(self, context: ServiceContext) -> None:
        self._context = context

    async def rows(
        self,
        actor: ActorContext,
        *,
        status: str | None = None,
        words: tuple[str, ...] = (),
        outcome: str | None = None,
        papers: CandidateFilter | None = None,
    ) -> list[dict[str, Any]]:
        """Every plan the queue's search finds, in the queue's order, one row each.

        The same filters as the list, and the same people: whoever sees the
        queue can take it away to work through.
        """
        async with self._context.uow_factory() as uow:
            return await self._paged(
                uow,
                actor.workspace_id,
                status=status,
                words=words,
                outcome=outcome,
                papers=papers,
            )

    async def group_rows(self, actor: ActorContext, group: ReportGroup) -> list[dict[str, Any]]:
        """Every paper behind one figure on the fetch report, one row each.

        The figure's own rule picks them — the same ``matches`` the report counted
        with — so the number on the page and the rows in the file are one answer,
        not two that have to be kept in step. The report is read first to learn
        which plans that rule picks; the queue is then read one status at a time,
        only the statuses the rule can match, and the plans it passed over are
        left behind.

        These cuts are the report's own, so they ask for what the report asks
        for: a status panel's download is a queue search anyone who sees the
        queue can run, but ``ask:nothing`` is only a figure on a page that
        stewards see.
        """
        actor.require(Capability.MANAGE_SCOPE)
        ws = actor.workspace_id
        rows: list[dict[str, Any]] = []
        async with self._context.uow_factory() as uow:
            report_rows = await uow.assets.plan_report_rows(ws)
            wanted = {row.plan_id for row in report_rows if group.matches(row)}
            if not wanted:
                return rows
            for status in sorted(group.statuses, key=status_order):
                rows.extend(await self._paged(uow, ws, status=status, keep=wanted.__contains__))
        return rows

    async def _paged(
        self,
        uow: UnitOfWork,
        ws: UUID,
        *,
        status: str | None = None,
        words: tuple[str, ...] = (),
        outcome: str | None = None,
        papers: CandidateFilter | None = None,
        keep: Callable[[UUID], bool] | None = None,
    ) -> list[dict[str, Any]]:
        """A row for every plan the search finds, a keyset page of the queue at a time.

        ``keep`` is asked of each plan's id before anything else is read for it:
        a figure's download pages the same queue as any other, and only pays for
        the papers that figure counted.
        """
        rows: list[dict[str, Any]] = []
        after: UUID | None = None
        while True:
            plans: list[AcquisitionPlan] = await uow.assets.list_plans(
                ws,
                status=status,
                limit=_BATCH,
                after_id=after,
                words=words,
                outcome=outcome,
                papers=papers,
            )
            if not plans:
                break
            chosen = plans if keep is None else [plan for plan in plans if keep(plan.id)]
            if chosen:
                work_ids = list(dict.fromkeys(plan.work_id for plan in chosen))
                summaries = await uow.works.get_summaries(ws, work_ids)
                identifiers = await uow.works.list_identifiers_for_works(ws, work_ids)
                attempts = await uow.assets.list_attempts_for_plans(
                    ws, [plan.id for plan in chosen]
                )
                for plan in chosen:
                    rows.append(
                        self._row(
                            plan,
                            summaries.get(plan.work_id),
                            identifiers.get(plan.work_id, []),
                            _latest(attempts.get(plan.id, [])),
                        )
                    )
            if len(plans) < _BATCH:
                break
            after = plans[-1].id
        return rows

    @staticmethod
    def _row(
        plan: AcquisitionPlan,
        summary: Any,
        identifiers: Sequence[Any],
        latest: AcquisitionAttempt | None,
    ) -> dict[str, Any]:
        # One value per scheme, the first in a stable order; any DOI scheme is the DOI.
        values: dict[str, str] = {}
        for identifier in identifiers:
            scheme = identifier.scheme.value
            key = "doi" if scheme in DOI_SCHEMES else scheme
            values.setdefault(key, identifier.value_display)
        return {
            "title": getattr(summary, "title", None),
            "first_author": getattr(summary, "first_author", None),
            "year": getattr(summary, "year", None),
            "journal": getattr(summary, "journal", None),
            "doi": values.get("doi"),
            "pmid": values.get("pmid"),
            "pmcid": values.get("pmcid"),
            "arxiv": values.get("arxiv"),
            **_links(values),
            "status": plan.status,
            "last_outcome": (
                "never tried"
                if latest is None
                else latest.outcome.value
                if latest.outcome
                else "pending"
            ),
            "last_tried_url": latest.source_url_redacted if latest else None,
            "licence": getattr(summary, "licence", None),
            "plan_id": str(plan.id),
            "work_id": str(plan.work_id),
        }
