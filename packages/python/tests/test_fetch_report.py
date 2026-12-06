"""The fetch report: statuses, why, and what a press of Fetch included papers would change."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

from lab_assistant.application.acquisition import (
    IMPLEMENTATION_VERSION,
    https_link,
    pmcid_in_url,
)
from lab_assistant.application.fetch_report import doi_prefix, note_pattern, report
from lab_assistant.application.ports import PlanReportRow

NOW = datetime(2026, 12, 6, tzinfo=UTC)


def row(status: str, **fields) -> PlanReportRow:
    defaults = {
        "routes": ("open_access_api", "open_repository", "user_assisted"),
        "worker_version": IMPLEMENTATION_VERSION,
    }
    return PlanReportRow(plan_id=uuid4(), work_id=uuid4(), status=status, **{**defaults, **fields})


class TestTheReport:
    def test_counts_each_status_with_its_reasons_sites_and_words(self) -> None:
        rows = [
            row("acquired", outcome="acquired", host="europepmc.org", has_file=True),
            *[
                row(
                    "partial",
                    outcome="robots_or_policy_blocked",
                    host="www.mdpi.com",
                    note=f"www.mdpi.com's robots.txt does not allow https://www.mdpi.com/{n}/pdf",
                    doi=f"10.3390/x{n}",
                    has_abstract=True,
                )
                for n in range(3)
            ],
            row("assisted", doi="10.1007/a", routes=("user_assisted",), worker_version=None),
            row("assisted", has_abstract=True, doi=None),
        ]
        view = report(rows, now=NOW.isoformat())
        assert [s["status"] for s in view["statuses"]] == ["acquired", "partial", "assisted"]
        partial = view["statuses"][1]
        [reason] = partial["reasons"]
        assert reason["outcome"] == "robots_or_policy_blocked" and reason["count"] == 3
        assert reason["hosts"] == [{"host": "www.mdpi.com", "count": 3}]
        # The three refusals name three links, and still read as one reason.
        assert reason["notes"] == [
            {"note": "www.mdpi.com's robots.txt does not allow <link>", "count": 3}
        ]
        assisted = view["statuses"][2]
        assert assisted["upload_only"] == 1 and assisted["no_identifier"] == 1
        assert {r["outcome"] for r in assisted["reasons"]} == {"none"}
        assert view["ask"] == {"full_text": 1, "abstract_only": 4, "nothing": 1, "in_progress": 0}
        assert view["publishers"][0] == {
            "prefix": "10.3390",
            "count": 3,
            "by_status": {"partial": 3},
        }

    def test_a_finished_fetch_still_planned_is_stale(self) -> None:
        rows = [
            row("planned", task_state="succeeded", has_file=True),
            row("planned", task_state="failed"),
            row("planned", task_state="ready"),
            row("planned"),
        ]
        assert report(rows, now=NOW.isoformat())["planned"] == {
            "queued": 1,
            "stale": 2,
            "stale_with_file": 1,
            "no_task": 1,
        }

    def test_counts_the_papers_europe_pmc_has_not_been_asked_about(self) -> None:
        rows = [
            # An older plan, without the route.
            row("partial", routes=("open_repository", "user_assisted"), doi="10.1/a"),
            # Asked by an older fetcher.
            row("assisted", worker_version="acquisition/5", doi="10.1/b"),
            # Asked by this one.
            row("assisted", doi="10.1/c"),
            # Queued: it will be asked.
            row("partial", routes=("user_assisted",), task_state="ready"),
        ]
        assert report(rows, now=NOW.isoformat())["europe_pmc"]["waiting"] == 2


def test_note_pattern_takes_out_links_pmcids_and_numbers() -> None:
    assert (
        note_pattern("journals.example refused automated downloads 6 times in a row")
        == "journals.example refused automated downloads N times in a row"
    )
    assert note_pattern(
        "Europe PMC lists this paper (PMC123) but holds no open full text of it"
    ) == ("Europe PMC lists this paper (PMC…) but holds no open full text of it")
    assert note_pattern(None) is None


def test_doi_prefix() -> None:
    assert doi_prefix("10.1007/s00253-020-1") == "10.1007"
    assert doi_prefix("not-a-doi") is None


def test_a_pmc_link_names_its_pmcid() -> None:
    assert pmcid_in_url("https://www.ncbi.nlm.nih.gov/pmc/articles/PMC123/pdf/a.pdf") == "PMC123"
    assert pmcid_in_url("https://pmc.ncbi.nlm.nih.gov/articles/pmc9/") == "PMC9"
    assert pmcid_in_url("https://europepmc.org/articles/PMC5?pdf=render") == "PMC5"
    assert pmcid_in_url("https://journal.example/PMC5") is None


def test_an_http_link_is_followed_over_https() -> None:
    assert https_link("http://repo.example/a.pdf") == "https://repo.example/a.pdf"
    assert https_link("https://repo.example/a.pdf") == "https://repo.example/a.pdf"
    assert https_link("ftp://repo.example/a.pdf") is None
