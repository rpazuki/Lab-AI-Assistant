"""Identity rule /2: a file is read where it says what it is before anywhere else.

Rule /1 took the paper's DOI anywhere in the first three pages as proof. Three
pages reach into most papers' references, so a paper that merely *cites* the one
asked for passed as it, and a correction notice, which prints the corrected
article's DOI and title, passed too. Each case below is one the rule met on the
lab's own corpus (1,225 files pacq fetched) or one pacq met before it.
"""

from __future__ import annotations

import io

import pytest

from lab_assistant.application.acquisition import IDENTITY_RULE, identity_evidence, same_doi
from lab_assistant.contracts.connector import Identifier, IdentifierScheme

TITLE = "Lipid accumulation in engineered Yarrowia lipolytica strains"
EXPECTED = "10.1234/yeast.2024.001"


def _doi(value: str = EXPECTED) -> tuple[Identifier, ...]:
    return (Identifier(scheme=IdentifierScheme.DOI, value=value),)


def _document(
    *pages: str, metadata: dict[str, str] | None = None, xmp: bytes | None = None
) -> bytes:
    """A real PDF with one page per text, each line of a text on its own line."""
    pypdf = pytest.importorskip("pypdf")
    from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

    writer = pypdf.PdfWriter()
    font = writer._add_object(
        DictionaryObject(
            {
                NameObject("/Type"): NameObject("/Font"),
                NameObject("/Subtype"): NameObject("/Type1"),
                NameObject("/BaseFont"): NameObject("/Helvetica"),
            }
        )
    )
    for text in pages:
        page = writer.add_blank_page(width=612, height=792)
        page[NameObject("/Resources")] = DictionaryObject(
            {NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})}
        )
        lines = [
            "(" + line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)") + ") Tj T*"
            for line in text.split("\n")
        ]
        stream = DecodedStreamObject()
        stream.set_data(f"BT /F1 10 Tf 12 TL 72 720 Td {' '.join(lines)} ET".encode("latin-1"))
        page[NameObject("/Contents")] = writer._add_object(stream)
    if metadata:
        writer.add_metadata(metadata)
    if xmp is not None:
        packet = DecodedStreamObject()
        packet.set_data(xmp)
        packet[NameObject("/Type")] = NameObject("/Metadata")
        packet[NameObject("/Subtype")] = NameObject("/XML")
        writer._root_object[NameObject("/Metadata")] = writer._add_object(packet)
    buffer = io.BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


def test_the_rule_checked_by_is_recorded_as_the_second() -> None:
    evidence = identity_evidence(_document(f"doi:{EXPECTED}"), _doi())
    assert evidence.as_metadata()["identity_rule"] == IDENTITY_RULE == "identifier-or-title/2"


class TestTheFileSaysItIsThePaper:
    def test_its_doi_on_the_first_page(self) -> None:
        evidence = identity_evidence(_document(f"{TITLE}\nhttps://doi.org/{EXPECTED}"), _doi())
        assert evidence.verified and evidence.basis == "identifier"

    def test_its_doi_set_with_a_typographic_hyphen(self) -> None:
        """Wiley prints DOIs with U+2010; read literally, they never matched."""
        content = _document("A page.", metadata={"/Subject": "doi:10.1111/1751‐7915.13459"})
        evidence = identity_evidence(content, _doi("10.1111/1751-7915.13459"))
        assert evidence.basis == "identifier"

    def test_its_doi_cut_at_a_line_break(self) -> None:
        content = _document("Isolation of endophytes\ndoi:10.21474/IJAR01\n/609 and more text")
        assert identity_evidence(content, _doi("10.21474/IJAR01/609")).basis == "identifier"

    def test_its_doi_in_the_xmp_packet(self) -> None:
        xmp = (
            b'<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF '
            b'xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#"><rdf:Description '
            b'xmlns:prism="http://prismstandard.org/namespaces/basic/3.0/">'
            b"<prism:doi>10.1234/yeast.2024.001</prism:doi>"
            b"</rdf:Description></rdf:RDF></x:xmpmeta>"
        )
        assert identity_evidence(_document("No DOI printed."), _doi()).basis is None
        assert (
            identity_evidence(_document("No DOI printed.", xmp=xmp), _doi()).basis == "identifier"
        )


class TestTheFileSaysItIsAnotherWork:
    def test_a_paper_that_only_cites_it_is_refused(self) -> None:
        """Rule /1 found the DOI in the references on page three and called it proof."""
        content = _document(
            "Sterol production in honeybee feed\nhttps://doi.org/10.5555/honeybee.7",
            "Introduction. Methods.",
            f"References\n1. Lipid factories. doi:{EXPECTED}",
        )
        evidence = identity_evidence(content, _doi(), TITLE)
        assert not evidence.verified
        assert evidence.conflicting_doi == "10.5555/honeybee.7"
        assert evidence.as_metadata()["identity_conflict"] == "10.5555/honeybee.7"

    def test_a_correction_notice_is_not_the_paper(self) -> None:
        """It prints the paper's DOI and whole title, and is still not the paper."""
        content = _document(
            f"Correction to: {TITLE}\nhttps://doi.org/10.5555/correction.3\n"
            f"The original article can be found online at doi:{EXPECTED}"
        )
        evidence = identity_evidence(content, _doi(), TITLE)
        assert not evidence.verified
        assert evidence.conflicting_doi == "10.5555/correction.3"

    def test_but_an_errata_own_record_is_answered_by_the_erratum(self) -> None:
        """Measured: three records in the lab's corpus are errata themselves."""
        content = _document(
            f"Erratum to: {TITLE}\ndoi:10.5555/erratum.1\nThe original article: doi:{EXPECTED}"
        )
        evidence = identity_evidence(content, _doi("10.5555/erratum.1"), f"Erratum to: {TITLE}")
        assert evidence.verified and evidence.basis == "identifier"

    def test_a_preprint_under_biorxivs_newer_prefix_is_marked(self) -> None:
        content = _document(
            f"bioRxiv preprint doi: https://doi.org/10.64898/2026.06.01.729246\n{TITLE}"
        )
        evidence = identity_evidence(content, _doi(), TITLE)
        assert evidence.verified and evidence.version == "preprint"

    def test_the_paper_under_a_second_doi_is_accepted_and_the_doi_kept(self) -> None:
        """A journal that moved publisher: the same article, two DOIs."""
        content = _document(f"{TITLE}\ndoi:10.1016/S1567-1356(02)00043-0")
        evidence = identity_evidence(content, _doi("10.1111/j.1567-1364.2002.tb00058.x"), TITLE)
        assert evidence.verified and evidence.basis == "title"
        assert evidence.conflicting_doi == "10.1016/s1567-1356(02)00043-0"

    def test_funder_and_journal_dois_name_no_work(self) -> None:
        content = _document(
            f"{TITLE}\nFunded by doi:10.13039/501100000780\nJournal doi 10.1111/(ISSN)1751-7915"
        )
        evidence = identity_evidence(content, _doi(), TITLE)
        assert evidence.verified and evidence.basis == "title"
        assert evidence.conflicting_doi is None


class TestTheFileSaysNothing:
    def test_its_doi_further_in_still_counts_when_the_front_names_none(self) -> None:
        content = _document("A cover sheet.", "Still no identifier.", f"doi:{EXPECTED}")
        assert identity_evidence(content, _doi()).basis == "identifier"

    def test_nothing_at_all_is_no_evidence(self) -> None:
        assert not identity_evidence(_document("Some other text entirely."), _doi(), TITLE).verified


@pytest.mark.parametrize(
    ("found", "expected"),
    [
        ("10.1016/s0167-4889(99)00087-7", "10.1016/S0167-4889(99)00087-7"),
        ("https://doi.org/10.1016/S0167-4889(99)00087-7).", "10.1016/S0167-4889(99)00087-7"),
        ("10.1101/022350doi", "10.1101/022350"),
        ("10.21474/ijar01", "10.21474/ijar01/609"),
        ("10.1007/s00216-021-03774-x⟩", "10.1007/s00216-021-03774-x"),
    ],
)
def test_a_doi_mangled_by_text_extraction_is_still_the_doi(found, expected) -> None:
    assert same_doi(found, expected)


@pytest.mark.parametrize(
    ("found", "expected"),
    [
        ("10.1101/2020.03.02.974352", "10.1016/j.ijfoodmicro.2021.109174"),
        ("10.1016/j.fm.2021.1037361", "10.1016/j.fm.2021.103736"),
        ("10.1016/j", "10.1016/j.fm.2021.103736"),
    ],
)
def test_a_different_doi_is_not_taken_for_it(found, expected) -> None:
    assert not same_doi(found, expected)
