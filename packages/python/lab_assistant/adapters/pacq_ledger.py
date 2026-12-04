"""Reading the ledger of pacq, the tool that fetched the lab's papers before this did.

pacq (the Papers_acquisition project) keeps one SQLite ledger: a row per paper it
was asked for, and a row per file it holds, with the DOI, checksum, licence and
open-access status it found. ``lab acquisition import-ledger`` reads it to bring
those files in through the ordinary assisted-upload path, without fetching any of
them again.

Three facts about that ledger shape what is read here.

**A publisher's file may carry more than the publisher sent.** pacq writes each
PDF's DOI into the file as an *incremental update*: bytes appended after the
original. The row's ``sha256`` and ``bytes`` still describe the original, so it is
recovered exactly by taking the first ``bytes`` bytes and checking their digest,
and that is what is imported. The appended DOI is pacq's claim about the file, and
the identity check here must find the paper in what the publisher sent, not in
what the fetcher wrote on it.

**A full-text XML file comes with a PDF typeset from it.** pacq fetched some papers
as the publisher's XML (Elsevier's article API) and typeset each as a PDF beside
it. Such a row's checksum is the XML's. Elsevier's XML is imported as it is: its
own parser keeps the paper's sections, which pacq's typesetting does not improve
on. Other XML is not read here, so the typeset PDF stands in for it, and its
provenance says it is a rendering.

**Only the classes asked for are read.** Nothing in ``licensed`` is imported
until a steward has decided what licensed papers may be used for.

The ledger is opened read-only: pacq may be running, and nothing here may change
its record.
"""

from __future__ import annotations

import hashlib
import sqlite3
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from lab_assistant.application.acquisition import detect_media_type
from lab_assistant.application.bulk_import import BulkFile
from lab_assistant.contracts.parsing import ELSEVIER_ARTICLE_XML
from lab_assistant.policy.rights import short_licence

__all__ = [
    "IMPORTED_CLASSES",
    "FilesUnreadable",
    "LedgerFile",
    "NotALedger",
    "Refusal",
    "bulk_files",
    "classes_in",
    "licence_expression",
    "read_ledger",
]

#: The access classes imported. pacq's other class, ``licensed``, waits for a
#: steward's decision on what licensed papers may be used for.
IMPORTED_CLASSES = frozenset({"open_access"})

_FILES = """
SELECT r.work_id, r.doi, f.path, f.sha256, f.bytes, f.access_class,
       f.licence_resolved, f.oa_status, f.strategy, f.source_url, f.retrieved_at, f.flags
FROM files AS f JOIN records AS r ON r.work_id = f.work_id
ORDER BY f.path
"""


class NotALedger(Exception):
    """The file is not a pacq ledger this reader understands."""


class FilesUnreadable(Exception):
    """The ledger's files are there, but this process may not look at them.

    Said once, with the fix, rather than as a traceback: the command usually runs
    in a container as a user of its own, and a folder copied in with ``scp`` is
    often readable only by the person who copied it.
    """


def _is_file(path: Path) -> bool:
    try:
        return path.is_file()
    except PermissionError as exc:
        raise FilesUnreadable(
            f"permission denied reading {path.parent}. This command runs as its own "
            "user, which must be able to read pacq's folder: run "
            "`chmod -R a+rX <pacq folder>` on the host and try again"
        ) from exc


@dataclass(frozen=True, slots=True)
class LedgerFile:
    """One file pacq holds, as its ledger records it."""

    work_id: str
    doi: str
    #: The file the ledger row names: a PDF, or the XML a PDF was typeset from.
    stored: Path
    #: The PDF to import, or ``None`` when only XML is held.
    pdf: Path | None
    #: Whether ``pdf`` was typeset by pacq from ``stored``, rather than sent by
    #: the publisher.
    rendering: bool
    sha256: str
    byte_length: int
    access_class: str
    licence: str | None
    oa_status: str | None
    strategy: str | None
    source_url: str | None
    retrieved_at: str | None
    flags: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Refusal:
    """A ledger file not offered for import, and why."""

    #: ``skipped`` when there is nothing to import yet, ``rejected`` when what is
    #: on disk is not what the ledger recorded.
    outcome: str
    filename: str
    detail: str


def _connect(ledger: Path) -> sqlite3.Connection:
    # ``mode=ro`` refuses every write, so a bug here cannot touch pacq's record.
    return sqlite3.connect(f"{ledger.resolve().as_uri()}?mode=ro", uri=True)


def classes_in(ledger: Path) -> dict[str, int]:
    """How many files the ledger holds in each access class."""
    try:
        with _connect(ledger) as connection:
            rows = connection.execute(
                "SELECT access_class, COUNT(*) FROM files GROUP BY access_class"
            ).fetchall()
    except sqlite3.Error as exc:
        raise NotALedger(f"{ledger} is not a pacq ledger ({exc})") from exc
    return {str(name): int(count) for name, count in rows}


def read_ledger(
    ledger: Path, *, root: Path | None = None, classes: Iterable[str] = IMPORTED_CLASSES
) -> list[LedgerFile]:
    """The files of the given access classes, with their paths resolved.

    ``root`` is the folder the ledger's relative paths start from: pacq's project
    folder, which by default is the parent of the ledger's own folder
    (``<pacq>/state/ledger.sqlite``).
    """
    root = root if root is not None else ledger.resolve().parent.parent
    wanted = frozenset(classes)
    try:
        with _connect(ledger) as connection:
            rows = connection.execute(_FILES).fetchall()
    except sqlite3.Error as exc:
        raise NotALedger(f"{ledger} is not a pacq ledger ({exc})") from exc
    files: list[LedgerFile] = []
    for row in rows:
        (work_id, doi, path, sha256, size, access_class) = row[:6]
        (licence, oa_status, strategy, source_url, retrieved_at, flags) = row[6:]
        if access_class not in wanted:
            continue
        stored = _resolve(str(path), root)
        rendering = _is_file(stored.with_suffix(".xml"))
        pdf = stored.with_suffix(".pdf")
        files.append(
            LedgerFile(
                work_id=str(work_id),
                doi=str(doi or ""),
                stored=stored,
                pdf=pdf if _is_file(pdf) else None,
                rendering=rendering,
                sha256=str(sha256),
                byte_length=int(size),
                access_class=str(access_class),
                licence=licence or None,
                oa_status=oa_status or None,
                strategy=strategy or None,
                source_url=source_url or None,
                retrieved_at=retrieved_at or None,
                flags=tuple(flag for flag in str(flags or "").split(",") if flag),
            )
        )
    return files


def _resolve(path: str, root: Path) -> Path:
    """A ledger path as a path here: pacq on Windows writes backslashes."""
    candidate = Path(path.replace("\\", "/"))
    return candidate if candidate.is_absolute() else root / candidate


def licence_expression(value: str | None) -> str | None:
    """A recorded licence as the rights rules compare it.

    Most of pacq's values are already short names (``cc-by``, ``cc-by-nc-nd``,
    ``public-domain``); a Creative Commons URL is read as its short name.
    """
    return short_licence(value)


def _provenance(entry: LedgerFile, form: str) -> dict[str, Any]:
    return {
        "tool": "pacq",
        "ledger_work_id": entry.work_id,
        "form": form,
        "route": entry.strategy,
        "source_url": entry.source_url,
        "retrieved_at": entry.retrieved_at,
        "access_class": entry.access_class,
        "oa_status": entry.oa_status,
        "licence_declared": entry.licence,
        # For a rendering, the digest of the XML it was typeset from.
        "ledger_sha256": entry.sha256,
    }


def _offer(entry: LedgerFile) -> BulkFile | Refusal:
    """What to import for one entry, or why nothing is.

    The publisher's own file first: Elsevier's XML is read by its own parser, which
    keeps the paper's sections, so it is preferred to the PDF pacq typeset from it.
    Other XML (a browser's view of a file, saved in its place) is not parsed, and
    the rendering beside it stands in.
    """

    def offered(form: str, path: Path, content: bytes, media_type: str) -> BulkFile:
        return BulkFile(
            filename=path.name,
            content=content,
            media_type=media_type,
            dois=(entry.doi,) if entry.doi else (),
            licence_expression=licence_expression(entry.licence),
            source=_provenance(entry, form),
        )

    xml_path = entry.stored.with_suffix(".xml")
    if xml_path.is_file():
        # The row's checksum is the XML's; a rendering beside the wrong XML is the
        # wrong paper.
        xml = xml_path.read_bytes()
        if hashlib.sha256(xml).hexdigest() != entry.sha256:
            return Refusal("rejected", xml_path.name, "the XML is not the one the ledger recorded")
        if detect_media_type(xml) == ELSEVIER_ARTICLE_XML:
            return offered("publisher_xml", xml_path, xml, ELSEVIER_ARTICLE_XML)
        if entry.pdf is None:
            return Refusal(
                "skipped",
                xml_path.name,
                "the XML is not a format read here, and nothing was typeset from it",
            )
        return offered("typeset_from_xml", entry.pdf, entry.pdf.read_bytes(), "application/pdf")
    if entry.pdf is None:  # pragma: no cover - a PDF row's own file is its PDF
        return Refusal("rejected", entry.stored.name, "the ledger names no file to import")
    body = entry.pdf.read_bytes()
    original = body[: entry.byte_length]
    if len(body) < entry.byte_length or hashlib.sha256(original).hexdigest() != entry.sha256:
        return Refusal(
            "rejected",
            entry.pdf.name,
            "the file is not the one the ledger recorded: its checksum differs",
        )
    # What the publisher sent, without anything pacq appended to it since.
    return offered("as_published", entry.pdf, original, "application/pdf")


def bulk_files(entries: Iterable[LedgerFile]) -> Iterator[BulkFile | Refusal]:
    """Each entry as a file for the bulk import, or the reason it is not one.

    Files are read one at a time, as they are asked for, so a large ledger is
    never held in memory at once.
    """
    for entry in entries:
        if not entry.stored.is_file():
            yield Refusal("rejected", entry.stored.name, "the ledger names a file that is gone")
            continue
        try:
            yield _offer(entry)
        except OSError as exc:
            # One unreadable file is reported and the rest go on.
            yield Refusal("rejected", entry.stored.name, f"cannot be read: {exc.strerror}")
