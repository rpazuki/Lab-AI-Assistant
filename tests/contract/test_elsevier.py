"""Elsevier's article API, and its XML read as what it is rather than guessed from a PDF.

The document below is Elsevier's format in miniature: the record (``coredata``),
figures and tables kept apart in ``ce:floats`` and cited by anchor, a passage in
two versions (online and print), a nested section, a CALS table with a spanning
header, highlights beside the abstract, and a reference list in the tail. Each
assertion is one thing the parser was measured getting right on the 615
documents of the lab's corpus that came this way.
"""

from __future__ import annotations

import httpx
import pytest

from lab_assistant.adapters.connectors.elsevier import ElsevierArticleConnector, article_facts
from lab_assistant.adapters.connectors.registry import live_connector_registry, registry_summary
from lab_assistant.adapters.parsers.elsevier import ElsevierParser
from lab_assistant.adapters.parsers.jats import JatsParser
from lab_assistant.adapters.parsers.registry import DEFAULT_PROFILES, default_parser_registry
from lab_assistant.application.acquisition import PERMITTED_MEDIA_TYPES, detect_media_type
from lab_assistant.config import Settings
from lab_assistant.contracts.connector import AcquisitionRequest, Identifier, IdentifierScheme
from lab_assistant.contracts.errors import ErrorClass, LabAssistantError
from lab_assistant.contracts.parsing import ELSEVIER_ARTICLE_XML, NodeKind
from tests.contract.test_scholarly_connectors import _Gate

DOI = "10.1016/j.yeast.2024.001"
TITLE = "Lipid accumulation in engineered Yarrowia lipolytica strains"

NAMESPACES = (
    'xmlns="http://www.elsevier.com/xml/svapi/article/dtd" '
    'xmlns:prism="http://prismstandard.org/namespaces/basic/2.0/" '
    'xmlns:dc="http://purl.org/dc/elements/1.1/" '
    'xmlns:xocs="http://www.elsevier.com/xml/xocs/dtd" '
    'xmlns:ce="http://www.elsevier.com/xml/common/dtd" '
    'xmlns:ja="http://www.elsevier.com/xml/ja/dtd" '
    'xmlns:bk="http://www.elsevier.com/xml/bk/dtd"'
)

FLOATS = """
<ce:floats>
 <ce:figure id="f1"><ce:label>Fig. 1</ce:label>
  <ce:caption><ce:simple-para>Lipid droplets under the microscope.</ce:simple-para></ce:caption>
  <ce:link locator="gr1"/></ce:figure>
 <ce:table id="t1"><ce:label>Table 1</ce:label>
  <ce:caption><ce:simple-para>Strains used.</ce:simple-para></ce:caption>
  <tgroup cols="3"><colspec colname="col1"/><colspec colname="col2"/><colspec colname="col3"/>
   <thead><row><entry>Strain</entry>
    <entry namest="col2" nameend="col3">Lipid content</entry></row></thead>
   <tbody><row><entry>W29</entry><entry>12%</entry><entry>18%</entry></row></tbody>
  </tgroup>
  <ce:table-footnote><ce:note-para>Dry weight.</ce:note-para></ce:table-footnote></ce:table>
 <ce:figure id="f2"><ce:label>Fig. 2</ce:label>
  <ce:caption><ce:simple-para>A figure no paragraph cites.</ce:simple-para></ce:caption></ce:figure>
</ce:floats>
"""

BODY = """
<ja:body view="all"><ce:sections>
 <ce:section id="s1" view="all"><ce:label>1</ce:label>
  <ce:section-title>Introduction</ce:section-title>
  <ce:para id="p1" view="all">Yarrowia lipolytica accumulates lipids
   <ce:cross-ref refid="b1">[1]</ce:cross-ref>, as shown in
   <ce:cross-ref refid="f1">Fig. 1</ce:cross-ref><ce:float-anchor refid="f1"/>.</ce:para>
  <ce:para>Oleaginous yeasts are those that store more than a fifth of their dry weight as
   lipid, most of it as triacylglycerol in lipid droplets, when nitrogen runs out and carbon
   does not. Engineering them for oils, sterols and other products depends on knowing where
   that carbon goes.</ce:para>
 </ce:section>
 <ce:section id="s2"><ce:label>2</ce:label>
  <ce:section-title>Materials and methods</ce:section-title>
  <ce:section id="s2.1"><ce:label>2.1</ce:label><ce:section-title>Strains</ce:section-title>
   <ce:para view="extended">The strains are listed in
    <ce:cross-ref refid="t1">Table 1</ce:cross-ref><ce:float-anchor refid="t1"/>.</ce:para>
   <ce:para view="compact-standard">The strains are listed in Table 1.</ce:para>
   <ce:list>
    <ce:list-item><ce:label>•</ce:label><ce:para>Glucose medium.</ce:para></ce:list-item>
    <ce:list-item><ce:label>•</ce:label><ce:para>Glycerol medium.</ce:para></ce:list-item>
   </ce:list>
  </ce:section>
 </ce:section>
</ce:sections></ja:body>
"""


def _article(
    *,
    open_access: bool = True,
    licence: str = "http://creativecommons.org/licenses/by/4.0/",
    body: str = BODY,
    item: str | None = None,
) -> bytes:
    flag = "true" if open_access else "false"
    item = item or (
        '<xocs:serial-item><ja:article xml:lang="en">'
        f"{FLOATS}"
        f"<ja:head><ce:title>{TITLE}</ce:title>"
        '<ce:abstract class="author-highlights"><ce:abstract-sec>'
        "<ce:simple-para>A highlight, not the abstract.</ce:simple-para>"
        "</ce:abstract-sec></ce:abstract>"
        '<ce:abstract class="author"><ce:section-title>Abstract</ce:section-title>'
        "<ce:abstract-sec><ce:simple-para>Oleaginous yeasts store lipids.</ce:simple-para>"
        "</ce:abstract-sec></ce:abstract></ja:head>"
        f"{body}"
        "<ja:tail><ce:acknowledgment><ce:para>We thank the funders.</ce:para></ce:acknowledgment>"
        '<ce:bibliography><ce:bibliography-sec><ce:bib-reference id="b1"><ce:label>[1]</ce:label>'
        "<ce:source-text>Smith J. Yeast lipids. 2020.</ce:source-text></ce:bib-reference>"
        "</ce:bibliography-sec></ce:bibliography></ja:tail></ja:article></xocs:serial-item>"
    )
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        f"<full-text-retrieval-response {NAMESPACES}><coredata>"
        f"<prism:doi>{DOI}</prism:doi><pii>S0000-0000(24)00001-1</pii>"
        f"<dc:title>{TITLE}</dc:title><prism:publicationName>Yeast Research</prism:publicationName>"
        "<prism:coverDate>2024-03-01</prism:coverDate>"
        "<dc:description>Abstract Oleaginous yeasts store lipids.</dc:description>"
        f"<openaccess>{int(open_access)}</openaccess><openaccessArticle>{flag}</openaccessArticle>"
        "<openArchiveArticle>false</openArchiveArticle>"
        f"<openaccessUserLicense>{licence}</openaccessUserLicense>"
        "</coredata><pubmed-id>38000001</pubmed-id>"
        f"<originalText><xocs:doc>{item}</xocs:doc></originalText>"
        "</full-text-retrieval-response>"
    ).encode()


def _parse(content: bytes):
    return ElsevierParser().parse(
        content,
        profile=DEFAULT_PROFILES[ELSEVIER_ARTICLE_XML],
        media_type=ELSEVIER_ARTICLE_XML,
    )


class TestRecognisingIt:
    def test_it_has_a_media_type_of_its_own(self) -> None:
        assert detect_media_type(_article(), declared="text/xml") == ELSEVIER_ARTICLE_XML
        assert ELSEVIER_ARTICLE_XML in PERMITTED_MEDIA_TYPES
        jats = b'<?xml version="1.0"?><article><front/></article>'
        assert detect_media_type(jats) == "application/xml"

    def test_each_xml_goes_to_its_own_parser_and_profile(self) -> None:
        registry = default_parser_registry()
        assert isinstance(registry.for_media_type(ELSEVIER_ARTICLE_XML), ElsevierParser)
        assert isinstance(registry.for_media_type("application/xml"), JatsParser)
        assert registry.profile_for(ELSEVIER_ARTICLE_XML).profile_id == "elsevier-default"


class TestReadingIt:
    def test_the_paper_keeps_its_own_section_names(self) -> None:
        document = _parse(_article()).rendition
        assert document.format == "elsevier"
        sections = [n for n in document.walk() if n.kind is NodeKind.SECTION]
        assert [(s.label, s.title) for s in sections] == [
            ("1 Introduction", "Introduction"),
            ("2 Materials and methods", "Materials and methods"),
            ("2.1 Strains", "Strains"),
        ]

    def test_the_authors_abstract_not_the_highlights(self) -> None:
        document = _parse(_article()).rendition
        [abstract] = [n for n in document.nodes if n.kind is NodeKind.ABSTRACT]
        assert abstract.text == "Oleaginous yeasts store lipids."

    def test_a_figure_follows_the_paragraph_that_first_cites_it(self) -> None:
        document = _parse(_article()).rendition
        introduction = next(n for n in document.nodes if n.label == "1 Introduction")
        paragraph, figure, _later = introduction.children
        assert paragraph.text == "Yarrowia lipolytica accumulates lipids [1], as shown in Fig. 1."
        assert figure.kind is NodeKind.FIGURE
        assert figure.text == "Fig. 1 Lipid droplets under the microscope."

    def test_a_figure_nobody_cites_is_kept(self) -> None:
        document = _parse(_article()).rendition
        figures = [n.label for n in document.walk() if n.kind is NodeKind.FIGURE]
        assert figures == ["Fig. 1", "Fig. 2"]

    def test_the_print_version_of_a_passage_is_not_read_twice(self) -> None:
        """175 of the corpus's 615 documents carry a passage online and in print."""
        document = _parse(_article()).rendition
        paragraphs = [n.text for n in document.walk() if n.kind is NodeKind.PARAGRAPH]
        assert paragraphs.count("The strains are listed in Table 1.") == 1
        assert document.quality.duplicate_paragraph_ratio == 0.0

    def test_a_table_keeps_its_cells_and_spans(self) -> None:
        document = _parse(_article()).rendition
        [table] = [n for n in document.walk() if n.kind is NodeKind.TABLE]
        cells = {(c.row, c.column): c for c in table.cells}
        assert cells[(0, 1)].text == "Lipid content" and cells[(0, 1)].column_span == 2
        assert cells[(0, 0)].is_header and not cells[(1, 0)].is_header
        assert [cells[(1, c)].text for c in range(3)] == ["W29", "12%", "18%"]
        assert [n.text for n in table.children] == ["Table 1 Strains used.", "Dry weight."]

    def test_a_list_is_a_list(self) -> None:
        document = _parse(_article()).rendition
        [listed] = [n for n in document.walk() if n.kind is NodeKind.LIST]
        assert [item.text for item in listed.children] == ["Glucose medium.", "Glycerol medium."]

    def test_references_are_apart_and_never_evidence(self) -> None:
        document = _parse(_article()).rendition
        [references] = [n for n in document.nodes if n.kind is NodeKind.REFERENCE_LIST]
        assert not references.is_focal
        assert [r.text for r in references.children] == ["[1] Smith J. Yeast lipids. 2020."]
        assert document.quality.reference_separation
        assert "We thank the funders." not in [n.text for n in document.walk()]

    def test_the_record_is_kept_as_observed_metadata(self) -> None:
        metadata = _parse(_article()).rendition.metadata_observed
        assert metadata["identifiers"] == {
            "doi": DOI,
            "pii": "S0000-0000(24)00001-1",
            "pmid": "38000001",
        }
        assert metadata["journal"] == "Yeast Research" and metadata["year"] == "2024"
        assert metadata["language"] == "en"

    def test_a_book_chapter_keeps_its_sections_without_a_body(self) -> None:
        chapter = (
            "<xocs:nonserial-item><bk:chapter><ce:label>3</ce:label><ce:title>Cypress</ce:title>"
            "<ce:sections><ce:section><ce:section-title>Uses</ce:section-title>"
            "<ce:para>Cypress oil is antimicrobial.</ce:para></ce:section></ce:sections>"
            "</bk:chapter></xocs:nonserial-item>"
        )
        document = _parse(_article(item=chapter)).rendition
        [section] = [n for n in document.walk() if n.kind is NodeKind.SECTION]
        assert section.label == "Uses"
        assert section.children[0].text == "Cypress oil is antimicrobial."

    def test_a_scan_is_read_from_its_recognised_text_and_says_so(self) -> None:
        words = " ".join(["Yeast grew on glucose and stored lipid."] * 60)
        scan = f"<xocs:meta/><xocs:rawtext>{words} References 1. Smith.</xocs:rawtext>"
        result = _parse(_article(item=scan))
        paragraphs = [n for n in result.rendition.walk() if n.kind is NodeKind.PARAGRAPH]
        assert len(paragraphs) >= 2
        assert any("scanned" in warning for warning in result.warnings)
        # Its references are run into the text: not separated, so it is degraded.
        assert not result.rendition.quality.reference_separation


class TestWhatTheResponseSays:
    def test_an_open_article_with_its_text(self) -> None:
        facts = article_facts(_article())
        assert facts.open_access and facts.full_text and facts.doi == DOI

    def test_a_record_without_the_article(self) -> None:
        assert not article_facts(_article(body="")).full_text


def _connector(handle) -> ElsevierArticleConnector:
    return ElsevierArticleConnector(
        request_identity="test",
        contact="lab@example.invalid",
        api_key="test-key-value",
        client=httpx.AsyncClient(transport=httpx.MockTransport(handle)),
    )


def _request(
    doi: str = DOI, publisher: str | None = None, *, keep_licensed: bool = False
) -> AcquisitionRequest:
    return AcquisitionRequest(
        identifiers=(Identifier(scheme=IdentifierScheme.DOI, value=doi),),
        route="open_repository",
        publisher=publisher,
        keep_licensed=keep_licensed,
    )


class TestTheConnector:
    async def test_an_open_article_is_fetched_with_its_licence(self) -> None:
        seen: list[httpx.Request] = []

        def handle(request: httpx.Request) -> httpx.Response:
            seen.append(request)
            return httpx.Response(200, content=_article())

        raw = await _connector(handle).acquire(_request())
        [request] = seen
        assert str(request.url) == f"https://api.elsevier.com/content/article/doi/{DOI}?view=FULL"
        assert request.headers["X-ELS-APIKey"] == "test-key-value"
        assert "test-key-value" not in str(request.url)
        assert raw.declared_media_type == ELSEVIER_ARTICLE_XML
        assert raw.licence_expression == "cc-by-4.0"
        assert "test-key-value" not in (raw.source_url_redacted or "")

    async def test_another_publishers_paper_is_not_asked_about(self) -> None:
        def handle(request: httpx.Request) -> httpx.Response:  # pragma: no cover
            raise AssertionError("no request should be made")

        with pytest.raises(LabAssistantError) as raised:
            await _connector(handle).acquire(_request("10.1371/journal.pone.0000001"))
        assert raised.value.context["not_served"] is True

    async def test_a_society_journal_elsevier_publishes_is_asked_about(self) -> None:
        served = ElsevierArticleConnector.serves
        doi = Identifier(scheme=IdentifierScheme.DOI, value="10.3168/jds.2007-0136")
        other = Identifier(scheme=IdentifierScheme.DOI, value="10.9999/x.1")
        assert served((doi,), None) == "10.3168/jds.2007-0136"
        assert served((other,), "Elsevier BV") == "10.9999/x.1"
        assert served((other,), "Public Library of Science") is None

    async def test_an_article_served_only_because_this_network_subscribes_is_refused(
        self,
    ) -> None:
        connector = _connector(
            lambda request: httpx.Response(200, content=_article(open_access=False))
        )
        with pytest.raises(LabAssistantError) as raised:
            await connector.acquire(_request())
        assert raised.value.error_class is ErrorClass.ENTITLEMENT_REQUIRED

    async def test_the_record_without_the_article_is_refused(self) -> None:
        connector = _connector(lambda request: httpx.Response(200, content=_article(body="")))
        with pytest.raises(LabAssistantError) as raised:
            await connector.acquire(_request())
        assert raised.value.error_class is ErrorClass.ENTITLEMENT_REQUIRED

    async def test_a_subscribed_article_is_returned_marked_licensed_when_it_may_be_kept(
        self,
    ) -> None:
        """For the archive (ADR-0031): marked, so it is decided as a licensed copy."""
        connector = _connector(
            lambda request: httpx.Response(200, content=_article(open_access=False, licence=""))
        )
        raw = await connector.acquire(_request(keep_licensed=True))
        assert raw.licensed
        assert raw.access_basis == "elsevier_article_api_subscription"
        assert raw.declared_media_type == ELSEVIER_ARTICLE_XML

    async def test_an_open_article_is_not_marked_licensed_either_way(self) -> None:
        connector = _connector(lambda request: httpx.Response(200, content=_article()))
        raw = await connector.acquire(_request(keep_licensed=True))
        assert not raw.licensed
        assert raw.access_basis == "elsevier_article_api_open_access"

    async def test_a_licensed_record_without_the_article_is_still_refused(self) -> None:
        """Off the subscribed network the API sends the record alone: nothing to keep."""
        connector = _connector(
            lambda request: httpx.Response(200, content=_article(open_access=False, body=""))
        )
        with pytest.raises(LabAssistantError) as raised:
            await connector.acquire(_request(keep_licensed=True))
        assert raised.value.error_class is ErrorClass.ENTITLEMENT_REQUIRED

    async def test_it_is_paced_through_the_site_gate_with_its_hourly_ceiling(self) -> None:
        recorded: list = []

        class Gate(_Gate):
            async def enter(self, host, *, policy=None) -> None:
                recorded.append(policy)
                await super().enter(host, policy=policy)

        gate = Gate()
        await _connector(lambda request: httpx.Response(200, content=_article())).acquire(
            _request(), gate=gate
        )
        assert gate.entered == ["api.elsevier.com"]
        assert gate.left == [("api.elsevier.com", False, True)]
        assert recorded[0].max_per_hour == 400

    async def test_a_rate_limit_rests_the_api(self) -> None:
        gate = _Gate()
        connector = _connector(lambda request: httpx.Response(429, headers={"retry-after": "60"}))
        with pytest.raises(LabAssistantError) as raised:
            await connector.acquire(_request(), gate=gate)
        assert raised.value.error_class is ErrorClass.RATE_LIMITED
        assert gate.left == [("api.elsevier.com", True, False)]


class TestRegistration:
    def _settings(self, **overrides) -> Settings:
        return Settings(
            database_url="memory://",
            object_store_root="/tmp/lab-assistant-elsevier-test",
            connector_contact="ops@example.invalid",
            **overrides,
        )

    def test_absent_without_a_key_and_says_why(self) -> None:
        registry = live_connector_registry(self._settings())
        assert "elsevier" not in registry.list_ids()
        absent = [row for row in registry_summary(registry) if "absent" in row]
        assert {"absent": ["elsevier"], "reason": "no LAB_ELSEVIER_API_KEY configured"} in absent

    def test_present_with_a_key_that_never_reaches_the_summary(self) -> None:
        registry = live_connector_registry(self._settings(elsevier_api_key="secret-key-value"))
        assert "elsevier" in registry.list_ids()
        assert "secret-key-value" not in repr(registry_summary(registry))
        assert "secret-key-value" not in repr(
            self._settings(elsevier_api_key="secret-key-value").redacted()
        )
