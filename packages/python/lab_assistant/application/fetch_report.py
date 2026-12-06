"""The fetch report: every included paper's fetch, by status, with why and what next.

The Progress page counts plans by status. This says, for each status, why its
papers are in it: the latest answer their sources gave (an outcome), the sites
that gave it, and the reasons those sites gave in their own words, with URLs and
numbers taken out so alike reasons count together. It also counts what each
status means for Ask (full text, abstract only, or nothing), the papers whose
label is stale (``planned`` with a fetch that has finished), the papers Europe
PMC has not been asked about by the current fetcher, and, for papers still
without a full text, the publishers behind them by DOI prefix, which is where
uploads or another licensed source would help most.

Every number is counted over the whole workspace each time the page loads.
Nothing here changes anything.
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from typing import Any

from lab_assistant.application.acquisition import IMPLEMENTATION_VERSION as FETCHER_VERSION
from lab_assistant.application.context import ActorContext, ServiceContext
from lab_assistant.application.ports import PlanReportRow
from lab_assistant.domain.assets import AcquisitionRoute
from lab_assistant.domain.states import AcquisitionState, TaskState
from lab_assistant.domain.workspace import Capability

__all__ = ["FetchReportService", "note_pattern"]

#: The order statuses are reported in: usable first, then what needs work.
ORDER = (
    AcquisitionState.ACQUIRED.value,
    AcquisitionState.ARCHIVED.value,
    AcquisitionState.PARTIAL.value,
    AcquisitionState.ASSISTED.value,
    AcquisitionState.PLANNED.value,
    AcquisitionState.UNAVAILABLE.value,
    AcquisitionState.FAILED.value,
    AcquisitionState.UNPLANNED.value,
)

#: Statuses whose paper has no full text Ask can read.
_WITHOUT_FULL_TEXT = frozenset(
    {
        AcquisitionState.ARCHIVED.value,
        AcquisitionState.PARTIAL.value,
        AcquisitionState.ASSISTED.value,
        AcquisitionState.UNAVAILABLE.value,
        AcquisitionState.FAILED.value,
    }
)

#: Task states in which the fetch is queued or running (a deferred one is ready, later).
_QUEUED = frozenset({TaskState.PENDING.value, TaskState.READY.value, TaskState.LEASED.value})

#: Task states in which the fetch has run to an end.
_FINISHED = frozenset({TaskState.SUCCEEDED.value, TaskState.FAILED.value})

HOSTS = 6
NOTES = 4
PUBLISHERS = 15

_LINK = re.compile(r"https?://\S+")
_PMCID = re.compile(r"\bPMC\d+\b", re.IGNORECASE)
_NUMBER = re.compile(r"\b\d+\b")


def note_pattern(note: str | None) -> str | None:
    """A source's reason without its link, PMCID or numbers, so alike reasons count together."""
    if not note:
        return None
    text = _LINK.sub("<link>", note.strip())
    text = _PMCID.sub("PMC…", text)
    text = _NUMBER.sub("N", text)
    text = " ".join(text.split())
    return text[:200] or None


def doi_prefix(doi: str | None) -> str | None:
    """A DOI's registrant prefix (``10.1007``), which names its publisher."""
    if not doi or not doi.startswith("10."):
        return None
    return doi.split("/", 1)[0]


def _top(counter: Counter[str], n: int, key: str) -> list[dict[str, Any]]:
    return [{key: value, "count": count} for value, count in counter.most_common(n)]


class FetchReportService:
    def __init__(self, context: ServiceContext) -> None:
        self._context = context

    async def view(self, actor: ActorContext) -> dict[str, Any]:
        actor.require(Capability.MANAGE_SCOPE)
        async with self._context.uow_factory() as uow:
            rows = await uow.assets.plan_report_rows(actor.workspace_id)
        return report(rows, now=self._context.now().isoformat())


def report(rows: list[PlanReportRow], *, now: str) -> dict[str, Any]:
    """The report over ``rows``: pure, so a test can hand it rows directly."""
    by_status: dict[str, list[PlanReportRow]] = defaultdict(list)
    for row in rows:
        by_status[row.status].append(row)
    statuses = []
    for status in sorted(by_status, key=lambda s: (ORDER.index(s) if s in ORDER else 99, s)):
        plans = by_status[status]
        reasons: dict[str, dict[str, Any]] = {}
        hosts: dict[str, Counter[str]] = defaultdict(Counter)
        notes: dict[str, Counter[str]] = defaultdict(Counter)
        for row in plans:
            outcome = row.outcome or "none"
            entry = reasons.setdefault(
                outcome, {"outcome": outcome, "count": 0, "by_current_fetcher": 0}
            )
            entry["count"] += 1
            if row.worker_version == FETCHER_VERSION:
                entry["by_current_fetcher"] += 1
            if row.host:
                hosts[outcome][row.host] += 1
            if pattern := note_pattern(row.note):
                notes[outcome][pattern] += 1
        ranked = sorted(reasons.values(), key=lambda r: (-r["count"], r["outcome"]))
        for entry in ranked:
            entry["hosts"] = _top(hosts[entry["outcome"]], HOSTS, "host")
            entry["notes"] = _top(notes[entry["outcome"]], NOTES, "note")
        statuses.append(
            {
                "status": status,
                "count": len(plans),
                "with_abstract": sum(1 for r in plans if r.has_abstract),
                "with_file": sum(1 for r in plans if r.has_file),
                "no_identifier": sum(1 for r in plans if not r.doi and not r.has_pmid),
                "upload_only": sum(1 for r in plans if not _automatic(r)),
                "queued": sum(1 for r in plans if r.task_state in _QUEUED),
                "reasons": ranked,
            }
        )

    planned = by_status.get(AcquisitionState.PLANNED.value, [])
    without_full_text = [r for r in rows if r.status in _WITHOUT_FULL_TEXT]
    publishers: dict[str, Counter[str]] = defaultdict(Counter)
    for row in without_full_text:
        prefix = doi_prefix(row.doi)
        if prefix:
            publishers[prefix][row.status] += 1
    publisher_rows = sorted(
        (
            {"prefix": prefix, "count": sum(counts.values()), "by_status": dict(counts)}
            for prefix, counts in publishers.items()
        ),
        key=lambda r: (-r["count"], r["prefix"]),
    )[:PUBLISHERS]

    def europe_pmc_waiting(row: PlanReportRow) -> bool:
        """Not yet asked of Europe PMC by DOI or PMID: the next press will ask."""
        return (
            row.status in _WITHOUT_FULL_TEXT
            and row.task_state not in _QUEUED
            and (
                AcquisitionRoute.OPEN_ACCESS_API.value not in row.routes
                or row.worker_version != FETCHER_VERSION
            )
        )

    return {
        "generated_at": now,
        "fetcher_version": FETCHER_VERSION,
        "total": len(rows),
        "ask": {
            "full_text": len(by_status.get(AcquisitionState.ACQUIRED.value, [])),
            "abstract_only": sum(
                1
                for r in rows
                if r.status != AcquisitionState.ACQUIRED.value
                and r.has_abstract
                and r.status != AcquisitionState.PLANNED.value
            ),
            "nothing": sum(
                1
                for r in rows
                if r.status != AcquisitionState.ACQUIRED.value
                and not r.has_abstract
                and r.status != AcquisitionState.PLANNED.value
            ),
            "in_progress": len(planned),
        },
        "statuses": statuses,
        "planned": {
            "queued": sum(1 for r in planned if r.task_state in _QUEUED),
            "stale": sum(1 for r in planned if r.task_state in _FINISHED),
            "stale_with_file": sum(1 for r in planned if r.task_state in _FINISHED and r.has_file),
            "no_task": sum(1 for r in planned if r.task_state is None),
        },
        "europe_pmc": {
            "waiting": sum(1 for r in rows if europe_pmc_waiting(r)),
            "with_pmcid": sum(1 for r in without_full_text if r.has_pmcid),
            "with_doi_or_pmid": sum(1 for r in without_full_text if r.doi or r.has_pmid),
        },
        "publishers": publisher_rows,
        "last_attempt_at": (
            last.isoformat()
            if (last := max((r.attempted_at for r in rows if r.attempted_at), default=None))
            else None
        ),
    }


def _automatic(row: PlanReportRow) -> bool:
    return any(route != AcquisitionRoute.USER_ASSISTED.value for route in row.routes)
