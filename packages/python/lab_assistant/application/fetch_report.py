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

Every number here is also a group of papers that can be taken away as a
spreadsheet. :class:`ReportGroup` names each figure the page shows and holds the
rule behind it, and :func:`report` counts with that same rule, so a figure and
its download are the same papers rather than two definitions kept in step by
hand. The statuses that have a panel of their own need no group: the queue's own
``status`` and ``outcome`` filters say exactly what those panels count.

Every number is counted over the whole workspace each time the page loads.
Nothing here changes anything.
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any

from lab_assistant.application.acquisition import IMPLEMENTATION_VERSION as FETCHER_VERSION
from lab_assistant.application.context import ActorContext, ServiceContext
from lab_assistant.application.ports import PlanReportRow
from lab_assistant.domain.assets import AcquisitionRoute
from lab_assistant.domain.states import AcquisitionState, TaskState
from lab_assistant.domain.workspace import Capability

__all__ = [
    "GROUPS",
    "ORDER",
    "FetchReportService",
    "ReportGroup",
    "doi_prefix",
    "europe_pmc_waiting",
    "group",
    "note_pattern",
    "status_order",
]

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

#: Statuses in which Ask has no full text and is not waiting for one either: every
#: status but ``acquired`` (which has the full text) and ``planned`` (still being
#: tried, so not yet an answer). A paper here is read as an abstract, or not at all.
_ASK_REST = frozenset(ORDER) - {AcquisitionState.ACQUIRED.value, AcquisitionState.PLANNED.value}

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


def status_order(status: str) -> tuple[int, str]:
    """Where a status sorts: :data:`ORDER`, then by name for anything not in it."""
    return (ORDER.index(status) if status in ORDER else len(ORDER), status)


def _top(counter: Counter[str], n: int, key: str) -> list[dict[str, Any]]:
    return [{key: value, "count": count} for value, count in counter.most_common(n)]


def europe_pmc_waiting(row: PlanReportRow) -> bool:
    """Not yet asked of Europe PMC by DOI or PMID: the next press of Fetch will ask."""
    return (
        row.status in _WITHOUT_FULL_TEXT
        and row.task_state not in _QUEUED
        and (
            AcquisitionRoute.OPEN_ACCESS_API.value not in row.routes
            or row.worker_version != FETCHER_VERSION
        )
    )


@dataclass(frozen=True)
class ReportGroup:
    """One figure on the report: the rule behind it, and what to call its download.

    The figures that cut across statuses — what Ask can use, what a press of Fetch
    would move, a publisher's papers still without a full text — cannot be asked
    for as a queue search: a search takes one status and no DOI prefix. So the
    rule lives here instead, and :func:`report` counts with it, which is what
    makes a figure and the spreadsheet behind it the same papers. Two rules, one
    counting and one selecting, would be free to drift, and the download that
    drifted would be short without saying so.

    ``statuses`` holds every status a matching plan can be in. It changes no
    answer; it is what lets a download read those statuses out of the queue
    rather than every plan in the workspace.
    """

    #: What a download asks for: ``ask:nothing``, ``publisher:10.1007``.
    key: str
    #: The filename part, so two downloads do not land on each other in a folder.
    stem: str
    statuses: frozenset[str]
    matches: Callable[[PlanReportRow], bool]


def _group(
    key: str, statuses: frozenset[str], matches: Callable[[PlanReportRow], bool]
) -> ReportGroup:
    return ReportGroup(key=key, stem=key.replace(":", "-"), statuses=statuses, matches=matches)


_ACQUIRED = frozenset({AcquisitionState.ACQUIRED.value})
_PLANNED = frozenset({AcquisitionState.PLANNED.value})

#: Every figure the report shows that is not a status panel, by the name its
#: download asks for. A publisher is not here: it is one group per DOI prefix,
#: built by :func:`publisher_group`.
GROUPS: dict[str, ReportGroup] = {
    g.key: g
    for g in (
        _group("ask:full_text", _ACQUIRED, lambda r: r.status in _ACQUIRED),
        _group("ask:abstract_only", _ASK_REST, lambda r: r.status in _ASK_REST and r.has_abstract),
        _group("ask:nothing", _ASK_REST, lambda r: r.status in _ASK_REST and not r.has_abstract),
        _group("ask:in_progress", _PLANNED, lambda r: r.status in _PLANNED),
        _group(
            "press:stale",
            _PLANNED,
            lambda r: r.status in _PLANNED and r.task_state in _FINISHED,
        ),
        _group(
            "press:no_task",
            _PLANNED,
            lambda r: r.status in _PLANNED and r.task_state is None,
        ),
        _group("press:europe_pmc", _WITHOUT_FULL_TEXT, europe_pmc_waiting),
    )
}

_PUBLISHER = "publisher:"
#: A DOI registrant prefix as :func:`doi_prefix` hands one back, and no more than
#: that: a download names its group in a filename, so nothing that is not a prefix
#: is accepted as one.
_PREFIX = re.compile(r"10\.[A-Za-z0-9._-]{1,32}")


def publisher_group(prefix: str) -> ReportGroup | None:
    """The papers still without a full text whose DOI is registered to ``prefix``."""
    if not _PREFIX.fullmatch(prefix):
        return None
    return _group(
        f"{_PUBLISHER}{prefix}",
        _WITHOUT_FULL_TEXT,
        lambda r: r.status in _WITHOUT_FULL_TEXT and doi_prefix(r.doi) == prefix,
    )


def group(key: str) -> ReportGroup | None:
    """The figure ``key`` names, or ``None`` when nothing on the report is called that."""
    if found := GROUPS.get(key):
        return found
    if key.startswith(_PUBLISHER):
        return publisher_group(key[len(_PUBLISHER) :])
    return None


def _count(rows: Iterable[PlanReportRow], key: str) -> int:
    """How many papers a figure counts, by the rule its download selects with."""
    matches = GROUPS[key].matches
    return sum(1 for row in rows if matches(row))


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
    for status in sorted(by_status, key=status_order):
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

    return {
        "generated_at": now,
        "fetcher_version": FETCHER_VERSION,
        "total": len(rows),
        "ask": {
            "full_text": _count(rows, "ask:full_text"),
            "abstract_only": _count(rows, "ask:abstract_only"),
            "nothing": _count(rows, "ask:nothing"),
            "in_progress": _count(rows, "ask:in_progress"),
        },
        "statuses": statuses,
        "planned": {
            "queued": sum(1 for r in planned if r.task_state in _QUEUED),
            "stale": _count(rows, "press:stale"),
            "stale_with_file": sum(1 for r in planned if r.task_state in _FINISHED and r.has_file),
            "no_task": _count(rows, "press:no_task"),
        },
        "europe_pmc": {
            "waiting": _count(rows, "press:europe_pmc"),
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
