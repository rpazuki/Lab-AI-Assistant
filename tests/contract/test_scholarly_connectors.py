"""Live connectors against the shapes the real sources send.

Each case is one a deployment met: a Crossref work with no issue date, and OpenAlex
refusing to page a keyless search. Offline: the HTTP client is a mock transport.
"""

from __future__ import annotations

import json
from urllib.parse import parse_qs, urlparse

import httpx
import pytest

from lab_assistant.adapters.connectors.base import cursor_for
from lab_assistant.adapters.connectors.registry import live_connector_registry
from lab_assistant.adapters.connectors.scholarly import (
    CrossrefConnector,
    DataCiteConnector,
    EuropePmcConnector,
    OpenAlexConnector,
    PubMedConnector,
    UnpaywallResolver,
    _markup_text,
    _openalex_abstract,
    citation_pdf_url,
)
from lab_assistant.config import Settings
from lab_assistant.contracts.connector import (
    AcquisitionRequest,
    Cursor,
    DiscoveryRequest,
    Identifier,
    IdentifierScheme,
)
from lab_assistant.contracts.errors import ErrorClass, LabAssistantError


def _years(record: dict) -> list:
    return [item["value"] for item in record["assertions"] if item["predicate"] == "year"]


class TestMissingYears:
    """A work without a year is a work without a year assertion, not a failed page."""

    @pytest.mark.parametrize(
        "issued",
        [{"date-parts": [[None]]}, {"date-parts": [[]]}, {"date-parts": []}, {}, None],
    )
    def test_crossref_without_an_issue_date(self, issued) -> None:
        record = CrossrefConnector._record({"DOI": "10.1234/no-date", "issued": issued})
        assert record["locator"] == "doi:10.1234/no-date"
        assert _years(record) == []

    def test_crossref_with_an_issue_date(self) -> None:
        record = CrossrefConnector._record(
            {"DOI": "10.1234/dated", "issued": {"date-parts": [[2021, 4, 2]]}}
        )
        assert _years(record) == [2021]

    def test_other_sources_ignore_a_year_that_is_not_one(self) -> None:
        assert _years(EuropePmcConnector._record({"id": "1", "pubYear": "n.d."})) == []
        assert _years(OpenAlexConnector._record({"id": "W1", "publication_year": None})) == []
        assert _years(OpenAlexConnector._record({"id": "W1", "publication_year": 2019})) == [2019]


def _request(connector: OpenAlexConnector) -> DiscoveryRequest:
    from lab_assistant.adapters.connectors.base import compile_query_fingerprint
    from lab_assistant.contracts.connector import CompiledQuery

    compiled = CompiledQuery(
        connector_id=connector.connector_id,
        connector_version=connector.connector_version,
        query_text="yarrowia",
        query_fingerprint=compile_query_fingerprint(
            connector_id=connector.connector_id,
            connector_version=connector.connector_version,
            query="yarrowia",
            parameters={},
        ),
    )
    return DiscoveryRequest(
        compiled_query=compiled,
        cursor=Cursor(
            connector_id=compiled.connector_id, query_fingerprint=compiled.query_fingerprint
        ),
    )


def _openalex(api_key: str | None, seen: list[dict]) -> OpenAlexConnector:
    """OpenAlex as it behaves now: page one for anyone, page two only with a key."""

    def handle(request: httpx.Request) -> httpx.Response:
        params = {name: values[0] for name, values in parse_qs(request.url.query.decode()).items()}
        seen.append(params)
        if params.get("cursor") != "*" and "api_key" not in params:
            return httpx.Response(401, json={"error": "API key required for cursor paging"})
        last = params.get("cursor") == "page-2"
        return httpx.Response(
            200,
            json={
                "meta": {"count": 2, "next_cursor": None if last else "page-2"},
                "results": [{"id": f"https://openalex.org/W{len(seen)}", "title": "A work"}],
            },
        )

    return OpenAlexConnector(
        request_identity="test",
        api_key=api_key,
        client=httpx.AsyncClient(transport=httpx.MockTransport(handle)),
    )


class TestOpenAlexKey:
    async def test_a_keyed_search_pages_and_never_stores_the_key(self) -> None:
        seen: list[dict] = []
        connector = _openalex("openalex-test-key", seen)
        pages = [page async for page in connector.discover(_request(connector))]
        assert len(pages) == 2
        assert all(params.get("api_key") == "openalex-test-key" for params in seen)
        for page in pages:
            stored = urlparse(page.response.url_redacted)
            assert "api_key" not in parse_qs(stored.query)

    async def test_a_keyless_search_says_which_setting_is_missing(self) -> None:
        seen: list[dict] = []
        connector = _openalex(None, seen)
        pages = []
        with pytest.raises(LabAssistantError) as raised:
            async for page in connector.discover(_request(connector)):
                pages.append(page)
        assert len(pages) == 1
        assert raised.value.error_class is ErrorClass.AUTHENTICATION_REQUIRED
        assert "LAB_OPENALEX_API_KEY" in str(raised.value)

    def test_the_setting_reaches_the_connector(self) -> None:
        settings = Settings(
            database_url="memory://",
            object_store_root="/tmp/lab-assistant-connector-test",
            openalex_api_key="openalex-test-key",
        )
        connector = live_connector_registry(settings).get("openalex")
        assert connector.api_key == "openalex-test-key"
        assert connector.capabilities.required_secret_names == frozenset({"OPENALEX_API_KEY"})

    def test_the_key_is_a_secret_setting(self) -> None:
        # Refused in committed config files, like every other credential.
        assert "openalex_api_key" in Settings.secret_field_names


def test_datacite_without_a_year() -> None:
    record = DataCiteConnector._record({"id": "10.5/x", "attributes": {"publicationYear": ""}})
    assert _years(record) == []


# ── fetching full text ─────────────────────────────────────────────────────
PDF = b"%PDF-1.7\n a paper"
DOI = Identifier(scheme=IdentifierScheme.DOI, value="10.1000/yeast")


class TestEuropePmcFullText:
    async def test_asks_for_xml_which_is_what_the_endpoint_serves(self) -> None:
        seen: list[str] = []

        def handle(request: httpx.Request) -> httpx.Response:
            seen.append(request.headers["accept"])
            if request.headers["accept"] != "application/xml":
                return httpx.Response(406)
            return httpx.Response(200, content=b"<article/>")

        connector = EuropePmcConnector(
            request_identity="test", client=httpx.AsyncClient(transport=httpx.MockTransport(handle))
        )
        raw = await connector.acquire(
            AcquisitionRequest(
                identifiers=(Identifier(scheme=IdentifierScheme.PMCID, value="PMC123"),),
                route="open_access_api",
            )
        )
        assert raw.content == b"<article/>" and seen == ["application/xml"]


class TestEuropePmcFindsThePmcid:
    """Most papers were found without a PMCID: Europe PMC is asked by DOI or PMID."""

    @staticmethod
    def _connector(results: list[dict], seen: list[str]) -> EuropePmcConnector:
        def handle(request: httpx.Request) -> httpx.Response:
            seen.append(str(request.url))
            if request.url.path.endswith("/search"):
                return httpx.Response(200, json={"resultList": {"result": results}})
            if request.url.path.endswith("/PMC42/fullTextXML"):
                return httpx.Response(200, content=b"<article/>")
            return httpx.Response(404)

        return EuropePmcConnector(
            request_identity="test", client=httpx.AsyncClient(transport=httpx.MockTransport(handle))
        )

    async def test_by_doi_with_the_licence_europe_pmc_records(self) -> None:
        seen: list[str] = []
        connector = self._connector(
            [
                # A preprint of another paper first: only the same DOI counts.
                {"doi": "10.1101/other", "pmcid": "PMC1", "isOpenAccess": "Y"},
                {"doi": "10.1000/YEAST", "pmcid": "PMC42", "isOpenAccess": "Y", "license": "cc by"},
            ],
            seen,
        )
        raw = await connector.acquire(
            AcquisitionRequest(identifiers=(DOI,), route="open_access_api")
        )
        assert raw.content == b"<article/>" and raw.licence_expression == "cc by"
        assert Identifier(scheme=IdentifierScheme.PMCID, value="PMC42") in raw.embedded_identifiers
        query = parse_qs(urlparse(seen[0]).query)["query"][0]
        assert query == 'DOI:"10.1000/yeast"'

    async def test_by_pmid_when_there_is_no_doi(self) -> None:
        seen: list[str] = []
        connector = self._connector([{"pmid": "123", "pmcid": "PMC42", "inEPMC": "Y"}], seen)
        pmid = Identifier(scheme=IdentifierScheme.PMID, value="123")
        raw = await connector.acquire(
            AcquisitionRequest(identifiers=(pmid,), route="open_access_api")
        )
        assert raw.content == b"<article/>"
        assert parse_qs(urlparse(seen[0]).query)["query"][0] == "EXT_ID:123 AND SRC:MED"

    async def test_a_paper_europe_pmc_lists_without_open_full_text_is_not_found(self) -> None:
        connector = self._connector([{"doi": "10.1000/yeast", "pmcid": "PMC42"}], [])
        with pytest.raises(LabAssistantError) as missing:
            await connector.acquire(AcquisitionRequest(identifiers=(DOI,), route="open_access_api"))
        assert missing.value.error_class is ErrorClass.NOT_FOUND
        assert "no open full text" in missing.value.detail

    async def test_nothing_to_ask_by(self) -> None:
        with pytest.raises(LabAssistantError) as missing:
            await self._connector([], []).acquire(
                AcquisitionRequest(identifiers=(), route="open_access_api")
            )
        assert missing.value.error_class is ErrorClass.NOT_FOUND


def _unpaywall(routes: dict[str, httpx.Response], seen: list[str]) -> UnpaywallResolver:
    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url).split("?")[0])
        for prefix, response in routes.items():
            if str(request.url).startswith(prefix):
                return response
        return httpx.Response(404)

    return UnpaywallResolver(
        request_identity="test",
        contact="lab@example.invalid",
        client=httpx.AsyncClient(transport=httpx.MockTransport(handle)),
    )


class TestUnpaywallFetch:
    async def test_the_link_discovery_found_is_fetched_first(self) -> None:
        seen: list[str] = []
        connector = _unpaywall(
            {"https://journal.example/paper.pdf": httpx.Response(200, content=PDF)}, seen
        )
        raw = await connector.acquire(
            AcquisitionRequest(
                identifiers=(DOI,),
                route="open_repository",
                target_url="https://journal.example/paper.pdf",
            )
        )
        assert raw.content == PDF and raw.declared_media_type == "application/pdf"
        # The site's robots.txt, then the link itself: no lookup was needed.
        assert seen == ["https://journal.example/robots.txt", "https://journal.example/paper.pdf"]

    async def test_without_a_link_unpaywall_is_asked_for_one(self) -> None:
        seen: list[str] = []
        lookup = httpx.Response(
            200,
            json={
                "best_oa_location": {"url_for_pdf": "https://repo.example/a.pdf"},
                "oa_locations": [],
            },
        )
        connector = _unpaywall(
            {
                "https://api.unpaywall.org/v2/10.1000/yeast": lookup,
                "https://repo.example/a.pdf": httpx.Response(200, content=PDF),
            },
            seen,
        )
        raw = await connector.acquire(
            AcquisitionRequest(identifiers=(DOI,), route="open_repository")
        )
        assert raw.content == PDF
        assert seen == [
            "https://api.unpaywall.org/v2/10.1000/yeast",
            "https://repo.example/robots.txt",
            "https://repo.example/a.pdf",
        ]

    async def test_a_redirect_is_followed_and_checked_again(self) -> None:
        seen: list[str] = []
        connector = _unpaywall(
            {
                "https://doi.example/x": httpx.Response(
                    302, headers={"location": "https://cdn.example/x.pdf"}
                ),
                "https://cdn.example/x.pdf": httpx.Response(200, content=PDF),
            },
            seen,
        )
        raw = await connector.acquire(
            AcquisitionRequest(
                identifiers=(), route="open_repository", target_url="https://doi.example/x"
            )
        )
        # Each hop is another site, whose own robots.txt is read before it is asked.
        assert raw.content == PDF and seen == [
            "https://doi.example/robots.txt",
            "https://doi.example/x",
            "https://cdn.example/robots.txt",
            "https://cdn.example/x.pdf",
        ]

        to_local = _unpaywall(
            {
                "https://doi.example/y": httpx.Response(
                    302, headers={"location": "https://127.0.0.1/secret"}
                )
            },
            [],
        )
        with pytest.raises(LabAssistantError) as refused:
            await to_local.acquire(
                AcquisitionRequest(
                    identifiers=(), route="open_repository", target_url="https://doi.example/y"
                )
            )
        assert refused.value.error_class is ErrorClass.POLICY_BLOCKED

    async def test_a_landing_page_is_not_a_pdf(self) -> None:
        connector = _unpaywall(
            {
                "https://journal.example/landing": httpx.Response(
                    200, content=b"<html>Sign in</html>"
                )
            },
            [],
        )
        with pytest.raises(LabAssistantError) as refused:
            await connector.acquire(
                AcquisitionRequest(
                    identifiers=(),
                    route="open_repository",
                    target_url="https://journal.example/landing",
                )
            )
        assert refused.value.error_class is ErrorClass.INVALID_CONTENT


class TestUnpaywallFollowsWhatPublishersServe:
    async def test_a_landing_page_naming_its_pdf_is_followed_once(self) -> None:
        seen: list[str] = []
        landing = (
            b'<html><head><meta name="citation_pdf_url" '
            b'content="/content/pdf/10.1000/yeast.pdf"></head><body>Article</body></html>'
        )
        connector = _unpaywall(
            {
                "https://link.example/article/10.1000/yeast": httpx.Response(200, content=landing),
                "https://link.example/content/pdf/10.1000/yeast.pdf": httpx.Response(
                    200, content=PDF
                ),
            },
            seen,
        )
        raw = await connector.acquire(
            AcquisitionRequest(
                identifiers=(DOI,),
                route="open_repository",
                target_url="https://link.example/article/10.1000/yeast",
            )
        )
        assert raw.content == PDF
        assert seen[-1] == "https://link.example/content/pdf/10.1000/yeast.pdf"

    async def test_an_http_link_is_asked_over_https(self) -> None:
        seen: list[str] = []
        connector = _unpaywall(
            {"https://repo.example/a.pdf": httpx.Response(200, content=PDF)}, seen
        )
        raw = await connector.acquire(
            AcquisitionRequest(
                identifiers=(), route="open_repository", target_url="http://repo.example/a.pdf"
            )
        )
        assert raw.content == PDF and all(url.startswith("https://") for url in seen)

    async def test_a_202_challenge_is_a_push_back_not_a_failure(self) -> None:
        connector = _unpaywall({"https://waf.example/a.pdf": httpx.Response(202, content=b"")}, [])
        with pytest.raises(LabAssistantError) as pushed:
            await connector.acquire(
                AcquisitionRequest(
                    identifiers=(), route="open_repository", target_url="https://waf.example/a.pdf"
                )
            )
        assert pushed.value.error_class is ErrorClass.RATE_LIMITED


def test_a_landing_pages_pdf_link_is_read_from_its_meta_tag() -> None:
    page = b"<meta content='http://x.example/a.pdf?v=1&amp;dl=1' name='citation_pdf_url'>"
    assert citation_pdf_url(page, base="https://x.example/") == "https://x.example/a.pdf?v=1&dl=1"
    assert citation_pdf_url(b"<html>no tag</html>", base="https://x.example/") is None


# ── abstracts ──────────────────────────────────────────────────────────────
PUBMED_XML = b"""<?xml version="1.0"?>
<PubmedArticleSet>
  <PubmedArticle>
    <MedlineCitation>
      <PMID>40836088</PMID>
      <Article>
        <Journal>
          <Title>Nature</Title>
          <JournalIssue><PubDate><Year>2025</Year></PubDate></JournalIssue>
        </Journal>
        <ArticleTitle>Engineered yeast provides rare but essential pollen sterols
          for honeybees.</ArticleTitle>
        <Abstract>
          <AbstractText Label="BACKGROUND">Honeybees need <i>sterols</i>.</AbstractText>
          <AbstractText Label="RESULTS">Yarrowia made them.</AbstractText>
        </Abstract>
        <AuthorList><Author><LastName>Moore</LastName><ForeName>Elynor</ForeName></Author></AuthorList>
        <Language>eng</Language>
      </Article>
      <MeshHeadingList>
        <MeshHeading><DescriptorName>Yarrowia</DescriptorName></MeshHeading>
        <MeshHeading><DescriptorName>Sterols</DescriptorName></MeshHeading>
      </MeshHeadingList>
    </MedlineCitation>
    <PubmedData>
      <ArticleIdList>
        <ArticleId IdType="pubmed">40836088</ArticleId>
        <ArticleId IdType="doi">10.1038/s41586-025-09431-y</ArticleId>
        <ArticleId IdType="pmc">PMC12507675</ArticleId>
      </ArticleIdList>
    </PubmedData>
  </PubmedArticle>
</PubmedArticleSet>"""


def _values(record: dict, predicate: str) -> list:
    return [item["value"] for item in record["assertions"] if item["predicate"] == predicate]


class TestAbstracts:
    async def test_pubmed_fetches_each_pages_records_after_the_search(self) -> None:
        seen: list[tuple[str, str]] = []

        def handle(request: httpx.Request) -> httpx.Response:
            seen.append((request.url.path.rsplit("/", 1)[-1], request.headers["accept"]))
            if request.url.path.endswith("esearch.fcgi"):
                return httpx.Response(
                    200, json={"esearchresult": {"idlist": ["40836088"], "count": "1"}}
                )
            return httpx.Response(200, content=PUBMED_XML)

        connector = PubMedConnector(
            request_identity="test", client=httpx.AsyncClient(transport=httpx.MockTransport(handle))
        )
        compiled = await connector.compile_query({"query": "yarrowia sterols"})
        [page] = [
            page
            async for page in connector.discover(
                DiscoveryRequest(
                    compiled_query=compiled, cursor=cursor_for(compiled, position=None)
                )
            )
        ]
        assert seen == [("esearch.fcgi", "application/json"), ("efetch.fcgi", "application/xml")]
        [record] = json.loads(page.response.body)["records"]
        assert _values(record, "title") == [
            "Engineered yeast provides rare but essential pollen sterols for honeybees"
        ]
        assert _values(record, "abstract") == [
            "Background: Honeybees need sterols.\n\nResults: Yarrowia made them."
        ]
        assert _values(record, "subject_term") == ["Yarrowia", "Sterols"]
        assert _values(record, "journal") == ["Nature"] and _values(record, "year") == [2025]
        schemes = {
            item["value"]["scheme"]
            for item in record["assertions"]
            if item["predicate"] == "identifier"
        }
        assert schemes == {"pmid", "doi", "pmcid"}

    def test_openalex_rebuilds_the_text_from_its_word_index(self) -> None:
        index = {"Yarrowia": [0], "makes": [1], "lipids": [2, 5], "and": [3], "more": [4]}
        assert _openalex_abstract(index) == "Yarrowia makes lipids and more lipids"
        assert _openalex_abstract(None) is None and _openalex_abstract({}) is None
        record = OpenAlexConnector._record(
            {"id": "https://openalex.org/W1", "title": "T", "abstract_inverted_index": index}
        )
        assert _values(record, "abstract") == ["Yarrowia makes lipids and more lipids"]

    def test_crossref_abstracts_lose_their_markup(self) -> None:
        jats = (
            "<jats:title>Abstract</jats:title><jats:p>Lipids &amp; "
            "<jats:italic>Y. lipolytica</jats:italic></jats:p>"
            "<jats:p>Second   paragraph.</jats:p>"
        )
        assert _markup_text(jats) == "Lipids & Y. lipolytica\n\nSecond paragraph."
        record = CrossrefConnector._record({"DOI": "10.1/x", "title": ["T"], "abstract": jats})
        assert _values(record, "abstract") == ["Lipids & Y. lipolytica\n\nSecond paragraph."]
        assert _markup_text("") is None


class _Gate:
    """A site gate that records what it was told, and can hold one site back."""

    def __init__(self, resting: frozenset[str] = frozenset()) -> None:
        self.resting = resting
        self.entered: list[str] = []
        self.left: list[tuple[str, bool, bool]] = []

    async def enter(self, host, *, policy=None) -> None:
        if host in self.resting:
            raise LabAssistantError(
                f"{host} is resting", context={"host": host, "deferred": True}
            ).with_class(ErrorClass.RATE_LIMITED)
        self.entered.append(host)

    async def leave(self, host, *, pushed_back=False, succeeded=False, retry_after_seconds=None):
        self.left.append((host, pushed_back, succeeded))


class TestUnpaywallPacesEachSite:
    request = AcquisitionRequest(
        identifiers=(DOI,), route="open_repository", target_url="https://journal.example/p.pdf"
    )

    async def test_every_site_is_asked_through_the_gate(self) -> None:
        seen: list[str] = []
        gate = _Gate()
        connector = _unpaywall(
            {"https://journal.example/p.pdf": httpx.Response(200, content=PDF)}, seen
        )
        await connector.acquire(self.request, gate=gate)
        # robots.txt is a request to the site too, and is paced like one.
        assert gate.entered == ["journal.example", "journal.example"]
        assert gate.left == [("journal.example", False, True), ("journal.example", False, True)]

    async def test_a_bot_wall_is_a_push_back_not_a_sign_in_page(self) -> None:
        gate = _Gate()
        wall = httpx.Response(
            403,
            headers={"server": "cloudflare", "content-type": "text/html"},
            content=b"<title>Just a moment...</title>",
        )
        connector = _unpaywall(
            {
                "https://journal.example/p.pdf": wall,
                "https://api.unpaywall.org": httpx.Response(404),
            },
            [],
        )
        with pytest.raises(LabAssistantError) as raised:
            await connector.acquire(self.request, gate=gate)
        assert raised.value.error_class is ErrorClass.RATE_LIMITED
        assert raised.value.context["host"] == "journal.example"
        assert ("journal.example", True, False) in gate.left

    async def test_a_plain_403_is_still_a_sign_in_page(self) -> None:
        gate = _Gate()
        connector = _unpaywall(
            {
                "https://journal.example/p.pdf": httpx.Response(403, content=b"Please log in"),
                "https://api.unpaywall.org": httpx.Response(404),
            },
            [],
        )
        with pytest.raises(LabAssistantError) as raised:
            await connector.acquire(self.request, gate=gate)
        assert raised.value.error_class is ErrorClass.AUTHENTICATION_REQUIRED
        assert ("journal.example", False, False) in gate.left

    async def test_a_resting_site_is_not_asked_and_wins_over_a_definite_answer(self) -> None:
        seen: list[str] = []
        lookup = httpx.Response(
            200,
            json={
                "best_oa_location": {"url_for_pdf": "https://repo.example/a.pdf"},
                "oa_locations": [],
            },
        )
        connector = _unpaywall(
            {
                "https://api.unpaywall.org": lookup,
                "https://repo.example/a.pdf": httpx.Response(404),
            },
            seen,
        )
        with pytest.raises(LabAssistantError) as raised:
            await connector.acquire(
                self.request, gate=_Gate(resting=frozenset({"journal.example"}))
            )
        # The resting publisher was never contacted; the paper waits for it.
        assert "https://journal.example/p.pdf" not in seen
        assert raised.value.context.get("deferred") is True


class TestLanguage:
    """Each source's language is kept, as it wrote it; summaries make it one code."""

    def test_pubmed(self) -> None:
        from lab_assistant.adapters.connectors.scholarly import _pubmed_records

        [record] = _pubmed_records(PUBMED_XML).values()
        assert [a["value"] for a in record if a["predicate"] == "language"] == ["eng"]

    def test_europe_pmc_crossref_and_openalex(self) -> None:
        assert _values(EuropePmcConnector._record({"id": "1", "language": "spa"}), "language") == [
            "spa"
        ]
        assert _values(
            CrossrefConnector._record({"DOI": "10.1/x", "language": "en"}), "language"
        ) == ["en"]
        assert _values(OpenAlexConnector._record({"id": "W1", "language": "fr"}), "language") == [
            "fr"
        ]
        assert _values(OpenAlexConnector._record({"id": "W1"}), "language") == []
