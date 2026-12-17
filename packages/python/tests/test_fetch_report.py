"""The fetch report: statuses, why, and what a press of Fetch included papers would change."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

from lab_assistant.application.acquisition import (
    IMPLEMENTATION_VERSION,
    https_link,
    pmcid_in_url,
)
from lab_assistant.application.fetch_report import (
    GROUPS,
    ORDER,
    doi_prefix,
    group,
    note_pattern,
    publisher_group,
    report,
)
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


class TestEveryFigureHasTheRowsBehindIt:
    """A figure on the report, and the spreadsheet behind it, are one answer.

    The figures that are not status panels cut across statuses, so no search of
    the queue can ask for them: each is counted by a group's rule and downloaded
    by the same rule. Checking the figures one at a time would pass happily while
    a new figure arrived with no download, or with a second rule written to match
    the first, so this walks every group there is and insists on a number for it.
    """

    def rows(self) -> list[PlanReportRow]:
        """A workspace with papers in every figure, and papers in none of them."""
        return [
            # Fetched: a full text for Ask, and in no other figure — not even
            # under its publisher, which counts only what is still missing.
            row("acquired", outcome="acquired", has_file=True, doi="10.1007/a"),
            # Abstract only.
            row("partial", has_abstract=True, doi="10.1007/b"),
            row("assisted", has_abstract=True, doi="10.3390/c"),
            # Nothing at all: no full text, and no abstract to stand in.
            row("failed", doi="10.3390/d"),
            row("unavailable"),
            # Planned: one queued, one that finished and was never marked, one
            # with no fetch task at all.
            row("planned", task_state="ready"),
            row("planned", task_state="succeeded", has_file=True),
            row("planned"),
            # Not asked of Europe PMC by this fetcher: one an older version asked,
            # one whose plan has no open-access route to ask on.
            row("archived", worker_version="acquisition/5", doi="10.1007/e"),
            row("partial", routes=("user_assisted",), doi="10.1007/f", has_abstract=True),
        ]

    def test_each_figure_counts_what_its_download_would_select(self) -> None:
        rows = self.rows()
        view = report(rows, now=NOW.isoformat())
        figures = {
            "ask:full_text": view["ask"]["full_text"],
            "ask:abstract_only": view["ask"]["abstract_only"],
            "ask:nothing": view["ask"]["nothing"],
            "ask:in_progress": view["ask"]["in_progress"],
            "press:stale": view["planned"]["stale"],
            "press:no_task": view["planned"]["no_task"],
            "press:europe_pmc": view["europe_pmc"]["waiting"],
        }
        assert set(figures) == set(GROUPS), "a figure with no number, or a number with no figure"
        for key, count in figures.items():
            picked = [r for r in rows if GROUPS[key].matches(r)]
            assert count > 0, f"{key} is not exercised by these rows"
            assert len(picked) == count, key
            # A download reads only these statuses out of the queue, so a row the
            # rule matches outside them would never reach the file.
            assert {r.status for r in picked} <= GROUPS[key].statuses, key

    def test_a_publisher_downloads_the_papers_counted_under_it(self) -> None:
        rows = self.rows()
        view = report(rows, now=NOW.isoformat())
        assert view["publishers"] == [
            {"prefix": "10.1007", "count": 3, "by_status": {"partial": 2, "archived": 1}},
            {"prefix": "10.3390", "count": 2, "by_status": {"assisted": 1, "failed": 1}},
        ]
        for publisher in view["publishers"]:
            figure = publisher_group(publisher["prefix"])
            picked = [r for r in rows if figure.matches(r)]
            assert len(picked) == publisher["count"], publisher["prefix"]
            assert {r.status for r in picked} <= figure.statuses
        # The fetched paper is Springer's too, and belongs to no publisher row:
        # the table is what is still missing, so its download must be as well.
        springer = publisher_group("10.1007")
        assert not any(r.status == "acquired" and springer.matches(r) for r in rows)


class TestNamingAFigure:
    def test_the_report_knows_its_own_figures_and_no_others(self) -> None:
        assert group("ask:nothing") is GROUPS["ask:nothing"]
        assert group("publisher:10.1007").stem == "publisher-10.1007"
        assert group("ask:everything") is None
        assert group("publisher:") is None

    def test_only_a_doi_prefix_names_a_publisher(self) -> None:
        # The name is written into a download's filename, so a prefix is all a
        # prefix may be: no path, no quotes, nothing to break out of a header.
        assert publisher_group("10.1007") is not None
        assert publisher_group("10.1007/s00253") is None
        assert publisher_group('10.1"; rm -rf /') is None
        assert publisher_group("../../etc/passwd") is None
        assert publisher_group("10." + "9" * 40) is None

    def test_every_status_is_ordered_so_the_ask_figures_cover_them_all(self) -> None:
        # "Abstract only" and "nothing" are every status but two, taken from
        # ORDER. A status missing from ORDER would be counted by neither, and
        # its papers would quietly belong to no figure at all.
        from lab_assistant.domain.states import AcquisitionState

        assert set(ORDER) == {state.value for state in AcquisitionState}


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
