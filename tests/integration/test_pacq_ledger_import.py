"""Importing what pacq already fetched: its ledger read, its files checked, nothing refetched.

The ledger here is built with pacq's own table definitions, so a change on either
side that breaks the reading shows up as a failure rather than as an import that
quietly finds nothing. The import itself is the bulk import's: what these tests
add is what the ledger knows and a folder of files does not — which paper each
file was fetched for, the licence it came under, and the publisher's original
bytes underneath anything pacq appended.
"""

# ruff: noqa: F811  -- `seeded` is the fixture shared from test_bulk_import.

from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pytest

from lab_assistant.adapters.pacq_ledger import (
    LedgerFile,
    Refusal,
    bulk_files,
    classes_in,
    licence_expression,
    read_ledger,
)
from lab_assistant.application.bulk_import import BulkFile, BulkImportService, FileOutcome
from lab_assistant.contracts.parsing import ELSEVIER_ARTICLE_XML
from lab_assistant.contracts.policy import PolicyAction
from tests.integration.test_bulk_import import _pdf, seeded  # noqa: F401

#: pacq's tables, as its ledger creates them.
PACQ_SCHEMA = """
CREATE TABLE records (
    work_id        TEXT PRIMARY KEY,
    doi            TEXT,
    title          TEXT,
    kind           TEXT NOT NULL,
    kind_reason    TEXT,
    source_file    TEXT,
    raw            TEXT NOT NULL,
    last_outcome   TEXT NOT NULL,
    last_tried_url TEXT,
    attempts       INTEGER NOT NULL DEFAULT 0,
    tries          INTEGER NOT NULL DEFAULT 0,
    first_seen     TEXT NOT NULL,
    last_updated   TEXT NOT NULL
);
CREATE TABLE files (
    work_id          TEXT PRIMARY KEY REFERENCES records (work_id),
    sha256           TEXT NOT NULL,
    path             TEXT NOT NULL,
    bytes            INTEGER NOT NULL,
    pages            INTEGER,
    access_class     TEXT NOT NULL,
    access_reason    TEXT,
    oa_status        TEXT,
    licence_resolved TEXT,
    strategy         TEXT,
    source_url       TEXT,
    recipe_domain    TEXT,
    flags            TEXT,
    retrieved_at     TEXT NOT NULL
);
"""

#: What pacq's DOI stamp appends: an incremental update after the original bytes.
APPENDED = b"\n1 0 obj << /doi (10.1234/waiting.one) >> endobj\n%%EOF\n"


class Pacq:
    """A pacq project folder: a ledger in ``state/`` and files in ``output/``."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.library = root / "output" / "library"
        (root / "state").mkdir(parents=True)
        self.ledger = root / "state" / "ledger.sqlite"
        with sqlite3.connect(self.ledger) as connection:
            connection.executescript(PACQ_SCHEMA)

    def hold(
        self,
        name: str,
        doi: str,
        body: bytes,
        *,
        recorded: bytes | None = None,
        access_class: str = "open_access",
        suffix: str = ".pdf",
        licence: str = "",
        oa_status: str = "bronze",
        flags: str = "",
        backslashes: bool = False,
    ) -> Path:
        """Write a file and its ledger rows. ``recorded`` is what the checksum covers."""
        folder = self.library / access_class
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"{name}{suffix}"
        path.write_bytes(body)
        recorded = body if recorded is None else recorded
        relative = path.relative_to(self.root).as_posix()
        if backslashes:
            relative = relative.replace("/", "\\")
        with sqlite3.connect(self.ledger) as connection:
            connection.execute(
                "INSERT INTO records (work_id, doi, title, kind, raw, last_outcome, "
                "first_seen, last_updated) VALUES (?, ?, ?, 'article', '{}', 'acquired', "
                "'2026-11-28', '2026-11-28')",
                (name, doi, name),
            )
            connection.execute(
                "INSERT INTO files (work_id, sha256, path, bytes, access_class, oa_status, "
                "licence_resolved, strategy, source_url, flags, retrieved_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, 'openalex_pdf', ?, ?, '2026-11-28T10:00:00')",
                (
                    name,
                    hashlib.sha256(recorded).hexdigest(),
                    relative,
                    len(recorded),
                    access_class,
                    oa_status,
                    licence,
                    f"https://repository.invalid/{name}.pdf",
                    flags,
                ),
            )
        return path


@pytest.fixture
def pacq(tmp_path: Path) -> Pacq:
    return Pacq(tmp_path / "pacq")


def _only(items: list[BulkFile | Refusal]) -> BulkFile | Refusal:
    assert len(items) == 1, items
    return items[0]


# --- reading the ledger ----------------------------------------------------------


class TestReadingTheLedger:
    def test_only_open_access_files_are_read(self, pacq: Pacq) -> None:
        pacq.hold("open", "10.1234/open", _pdf(first_page="Open."))
        pacq.hold("paid", "10.1234/paid", _pdf(first_page="Paid."), access_class="licensed")
        assert [entry.work_id for entry in read_ledger(pacq.ledger)] == ["open"]
        assert classes_in(pacq.ledger) == {"licensed": 1, "open_access": 1}

    def test_windows_paths_are_found_from_the_project_folder(self, pacq: Pacq) -> None:
        path = pacq.hold("win", "10.1234/win", _pdf(first_page="Win."), backslashes=True)
        [entry] = read_ledger(pacq.ledger)
        assert entry.stored == path
        assert entry.pdf == path and not entry.rendering

    def test_the_ledger_is_not_changed_by_reading_it(self, pacq: Pacq) -> None:
        pacq.hold("open", "10.1234/open", _pdf(first_page="Open."))
        before = pacq.ledger.read_bytes()
        list(bulk_files(read_ledger(pacq.ledger)))
        assert pacq.ledger.read_bytes() == before

    def test_a_folder_it_may_not_enter_is_one_clear_error(self, pacq: Pacq, monkeypatch) -> None:
        """Seen on a server: the container's user could not enter a folder copied by scp."""
        from lab_assistant.adapters.pacq_ledger import FilesUnreadable

        pacq.hold("open", "10.1234/open", _pdf(first_page="Open."))

        def denied(self: Path) -> bool:
            raise PermissionError(13, "Permission denied", str(self))

        monkeypatch.setattr(Path, "is_file", denied)
        with pytest.raises(FilesUnreadable, match="chmod -R a\\+rX"):
            read_ledger(pacq.ledger)

    def test_one_unreadable_file_is_reported_and_the_rest_go_on(
        self, pacq: Pacq, monkeypatch
    ) -> None:
        locked = pacq.hold("locked", "10.1234/locked", _pdf(first_page="Locked."))
        pacq.hold("open", "10.1234/open", _pdf(first_page="Open."))
        read_bytes = Path.read_bytes

        def guarded(self: Path) -> bytes:
            if self == locked:
                raise PermissionError(13, "Permission denied", str(self))
            return read_bytes(self)

        monkeypatch.setattr(Path, "read_bytes", guarded)
        first, second = list(bulk_files(read_ledger(pacq.ledger)))
        assert isinstance(first, Refusal) and first.outcome == "rejected"
        assert first.detail == "cannot be read: Permission denied"
        assert isinstance(second, BulkFile)

    def test_something_else_is_not_read_as_a_ledger(self, tmp_path: Path) -> None:
        from lab_assistant.adapters.pacq_ledger import NotALedger

        other = tmp_path / "other.sqlite"
        with sqlite3.connect(other) as connection:
            connection.execute("CREATE TABLE notes (text TEXT)")
        with pytest.raises(NotALedger):
            read_ledger(other)


@pytest.mark.parametrize(
    ("recorded", "expected"),
    [
        ("cc-by", "cc-by"),
        ("cc-by-nc-nd", "cc-by-nc-nd"),
        ("https://creativecommons.org/licenses/by/4.0/", "cc-by-4.0"),
        ("http://creativecommons.org/licenses/by-nc/3.0/", "cc-by-nc-3.0"),
        ("https://creativecommons.org/publicdomain/zero/1.0/", "cc0-1.0"),
        ("public-domain", "public-domain"),
        # Not an open licence, and kept as written: it is what the source said.
        (
            "https://www.elsevier.com/tdm/userlicense/1.0/",
            "https://www.elsevier.com/tdm/userlicense/1.0/",
        ),
        ("other-oa", "other-oa"),
        ("", None),
        (None, None),
    ],
)
def test_a_licence_is_read_as_the_rights_rules_compare_it(recorded, expected) -> None:
    assert licence_expression(recorded) == expected


# --- what is offered for import --------------------------------------------------


class TestTheFilesOffered:
    def test_a_stamped_file_is_imported_as_the_publisher_sent_it(self, pacq: Pacq) -> None:
        """pacq appends the DOI it was asked for; that is its claim, not the publisher's."""
        original = _pdf(first_page="Lipid accumulation in yeast.")
        pacq.hold(
            "stamped",
            "10.1234/waiting.one",
            original + APPENDED,
            recorded=original,
            licence="cc-by",
            flags="doi_stamped",
        )
        offered = _only(list(bulk_files(read_ledger(pacq.ledger))))
        assert isinstance(offered, BulkFile)
        assert offered.content == original
        assert offered.dois == ("10.1234/waiting.one",)
        assert offered.licence_expression == "cc-by"
        assert offered.source is not None
        assert offered.source["tool"] == "pacq"
        assert offered.source["form"] == "as_published"
        assert offered.source["oa_status"] == "bronze"

    def test_a_file_changed_since_it_was_recorded_is_refused(self, pacq: Pacq) -> None:
        pacq.hold(
            "changed",
            "10.1234/changed",
            _pdf(first_page="Edited afterwards."),
            recorded=_pdf(first_page="As fetched."),
        )
        refused = _only(list(bulk_files(read_ledger(pacq.ledger))))
        assert isinstance(refused, Refusal)
        assert refused.outcome == "rejected"
        assert "checksum" in refused.detail

    def test_elseviers_own_xml_is_offered_before_pacqs_rendering_of_it(self, pacq: Pacq) -> None:
        """Its parser keeps the paper's sections; the typesetting adds nothing to read."""
        xml = b"<full-text-retrieval-response><coredata/></full-text-retrieval-response>"
        stored = pacq.hold("typeset", "10.1016/j.typeset", xml, suffix=".xml", flags="xml")
        stored.with_suffix(".pdf").write_bytes(_pdf(first_page="Typeset from XML."))
        offered = _only(list(bulk_files(read_ledger(pacq.ledger))))
        assert isinstance(offered, BulkFile)
        assert offered.content == xml and offered.filename == "typeset.xml"
        assert offered.media_type == ELSEVIER_ARTICLE_XML
        assert offered.source is not None and offered.source["form"] == "publisher_xml"

    def test_a_rendering_stands_in_for_xml_not_read_here(self, pacq: Pacq) -> None:
        """A browser's view of a file, saved in its place: pacq typeset it all the same."""
        xml = b"<html><body>&lt;component&gt;</body></html>"
        stored = pacq.hold("typeset", "10.1111/j.typeset", xml, suffix=".xml", flags="xml")
        rendering = _pdf(first_page="Typeset from XML. https://doi.org/10.1111/j.typeset")
        stored.with_suffix(".pdf").write_bytes(rendering)
        offered = _only(list(bulk_files(read_ledger(pacq.ledger))))
        assert isinstance(offered, BulkFile)
        assert offered.content == rendering
        assert offered.filename == "typeset.pdf"
        assert offered.source is not None and offered.source["form"] == "typeset_from_xml"

    def test_a_rendering_beside_the_wrong_xml_is_refused(self, pacq: Pacq) -> None:
        stored = pacq.hold(
            "typeset", "10.1016/j.typeset", b"<other/>", recorded=b"<recorded/>", suffix=".xml"
        )
        stored.with_suffix(".pdf").write_bytes(_pdf(first_page="Typeset."))
        refused = _only(list(bulk_files(read_ledger(pacq.ledger))))
        assert isinstance(refused, Refusal) and refused.outcome == "rejected"

    def test_xml_with_nothing_typeset_from_it_waits(self, pacq: Pacq) -> None:
        pacq.hold("bare", "10.1016/j.bare", b"<xml/>", suffix=".xml", flags="xml")
        skipped = _only(list(bulk_files(read_ledger(pacq.ledger))))
        assert isinstance(skipped, Refusal) and skipped.outcome == "skipped"

    def test_a_missing_file_is_reported_not_skipped_over(self, pacq: Pacq) -> None:
        pacq.hold("gone", "10.1234/gone", _pdf(first_page="Gone.")).unlink()
        refused = _only(list(bulk_files(read_ledger(pacq.ledger))))
        assert isinstance(refused, Refusal) and refused.outcome == "rejected"
        assert "gone" in refused.detail

    def test_entries_are_read_only_when_asked_for(self, pacq: Pacq) -> None:
        pacq.hold("first", "10.1234/first", _pdf(first_page="First."))
        entries: list[LedgerFile] = read_ledger(pacq.ledger)
        offered = bulk_files(entries)
        entries[0].pdf.unlink()  # type: ignore[union-attr]
        # Nothing was read when the iterator was made, so the loss is seen.
        assert isinstance(next(offered), Refusal)


# --- through the bulk import -------------------------------------------------------


class TestThroughTheBulkImport:
    async def test_the_recorded_doi_is_matched_without_reading_the_file(self, seeded) -> None:
        harness, actor, plans = seeded
        # Neither the name nor the content says which paper this is.
        [result] = await BulkImportService(harness.context, harness.orchestrator).run(
            actor,
            files=[
                BulkFile(
                    "2024-a-title__10-1234-waiting-one.pdf",
                    b"%PDF-1.7",
                    dois=("10.1234/WAITING.ONE",),
                )
            ],
            access_basis="open_access_copy",
            attestation="",
            dry_run=True,
        )
        assert result.outcome is FileOutcome.MATCHED
        assert result.plan_id == plans["10.1234/waiting.one"]

    async def test_a_paper_already_acquired_is_reported_as_such(self, seeded) -> None:
        harness, actor, _ = seeded
        [result] = await BulkImportService(harness.context, harness.orchestrator).run(
            actor,
            files=[BulkFile("held.pdf", b"%PDF-1.7", dois=("10.1234/already.acquired",))],
            access_basis="open_access_copy",
            attestation="",
            dry_run=True,
        )
        assert result.outcome is FileOutcome.UNMATCHED
        assert "acquired" in (result.detail or "")

    @pytest.mark.parametrize(
        ("licence", "exportable"),
        [
            # An open licence permits what one person's attested access does not.
            ("cc-by", True),
            (None, False),
        ],
    )
    async def test_the_declared_licence_reaches_the_rights_decision(
        self, seeded, licence, exportable
    ) -> None:
        harness, actor, _ = seeded
        content = _pdf(first_page="Lipid accumulation. doi:10.1234/waiting.one")
        source = {"tool": "pacq", "route": "openalex_pdf", "oa_status": "gold"}
        [result] = await BulkImportService(harness.context, harness.orchestrator).run(
            actor,
            files=[
                BulkFile(
                    "paper.pdf",
                    content,
                    "application/pdf",
                    dois=("10.1234/waiting.one",),
                    licence_expression=licence,
                    source=source,
                )
            ],
            access_basis="open_access_copy",
            attestation="Open-access copy fetched by pacq.",
        )
        assert result.outcome in (FileOutcome.IMPORTED, FileOutcome.BLOCKED), result.detail
        async with harness.context.uow_factory() as uow:
            asset = await uow.assets.get_asset(actor.workspace_id, result.asset_id)
            assert asset is not None
            decision = await uow.policies.get_rights_decision(
                actor.workspace_id, asset.rights_decision_id
            )
        assert decision is not None
        assert decision.licence_expression == licence
        assert decision.permits(PolicyAction.PROCESS_LOCAL)
        assert decision.permits(PolicyAction.EXPORT_EVIDENCE) is exportable
        assert asset.metadata["source"] == source


# --- lab acquisition import-ledger -------------------------------------------------


async def _import_ledger(harness, actor, pacq: Pacq, *, dry_run: bool, attestation: str = ""):
    from lab_assistant.cli.main import _acquisition

    container = SimpleNamespace(
        context=harness.context, orchestrator=harness.orchestrator, shutdown=[]
    )
    return await _acquisition(
        SimpleNamespace(
            acquisition_command="import-ledger",
            ledger=str(pacq.ledger),
            pacq_root=None,
            workspace="rla-lab",
            actor=str(actor.user_id),
            access_basis="open_access_copy",
            attestation=attestation,
            dry_run=dry_run,
        ),
        harness.settings,
        container=container,
    )


class TestCommandLine:
    async def test_a_dry_run_reports_every_file_and_imports_none(
        self, seeded, pacq: Pacq, capsys
    ) -> None:
        harness, actor, plans = seeded
        original = _pdf(first_page="Lipid accumulation. doi:10.1234/waiting.one")
        pacq.hold("one", "10.1234/waiting.one", original + APPENDED, recorded=original)
        pacq.hold("held", "10.1234/already.acquired", _pdf(first_page="Held."))
        pacq.hold("unknown", "10.1234/not.in.this.workspace", _pdf(first_page="Elsewhere."))
        pacq.hold("xml", "10.1016/j.bare", b"<xml/>", suffix=".xml")
        pacq.hold("paid", "10.1234/waiting.two", _pdf(first_page="Paid."), access_class="licensed")

        code = await _import_ledger(harness, actor, pacq, dry_run=True)

        lines = capsys.readouterr().out.splitlines()
        assert code == 0, lines
        assert lines[0] == "4 file(s) in open_access; not read: 1 licensed"
        assert json.loads(lines[-1]) == {"matched": 1, "skipped": 1, "unmatched": 2}
        assert any(
            line.startswith("matched") and f"plan={plans['10.1234/waiting.one']}" in line
            for line in lines
        )
        # The licensed paper's plan is waiting, and stays so.
        async with harness.context.uow_factory() as uow:
            plan = await uow.assets.get_plan(actor.workspace_id, plans["10.1234/waiting.two"])
            one = await uow.assets.get_plan(actor.workspace_id, plans["10.1234/waiting.one"])
        assert plan is not None and plan.status == "failed"
        assert one is not None and one.status == "assisted"

    async def test_an_import_brings_in_the_publishers_bytes(
        self, seeded, pacq: Pacq, capsys
    ) -> None:
        harness, actor, plans = seeded
        original = _pdf(first_page="Lipid accumulation. doi:10.1234/waiting.one")
        pacq.hold(
            "one",
            "10.1234/waiting.one",
            original + APPENDED,
            recorded=original,
            licence="https://creativecommons.org/licenses/by/4.0/",
        )

        code = await _import_ledger(
            harness, actor, pacq, dry_run=False, attestation="Open-access copies fetched by pacq."
        )

        out = capsys.readouterr().out
        assert code == 0, out
        async with harness.context.uow_factory() as uow:
            plan = await uow.assets.get_plan(actor.workspace_id, plans["10.1234/waiting.one"])
            assert plan is not None
            [asset] = [
                a
                for a in await uow.assets.list_assets(actor.workspace_id)
                if a.work_id == plan.work_id
            ]
            decision = await uow.policies.get_rights_decision(
                actor.workspace_id, asset.rights_decision_id
            )
        assert asset.sha256 == hashlib.sha256(original).hexdigest()
        assert asset.identity_verified
        assert decision is not None and decision.licence_expression == "cc-by-4.0"
        assert plan.status == "acquired"

    async def test_a_ledger_that_is_not_there_is_an_error(self, seeded, tmp_path: Path) -> None:
        harness, actor, _ = seeded
        missing = SimpleNamespace(ledger=tmp_path / "state" / "nothing.sqlite")
        code = await _import_ledger(harness, actor, missing, dry_run=True)  # type: ignore[arg-type]
        assert code == 1
