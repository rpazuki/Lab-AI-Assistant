"""Elsevier's article API: the full text of Elsevier's articles, as XML.

Elsevier links no PDF that an automated client may fetch: ScienceDirect answers
one with a bot check. What it offers machines instead is its article API, which
serves the full text as XML. pacq, which fetched the lab's corpus before this
did, took 983 papers this way, 616 of them open access; it was the largest single
route it had.

Four things shape this connector.

**Only Elsevier's papers are asked about.** The API is paced slowly (a request
every few seconds, 400 an hour), so asking it about every paper would hold the
whole fetch up behind it. A paper is Elsevier's when discovery recorded Elsevier
as its publisher, or when its DOI has a prefix Elsevier serves: its own
(``10.1016``) and the society journals it hosts, measured on pacq's corpus. Any
other paper is declined without a request (``not_served``), and that is no
attempt.

**Open access is what Elsevier's own record says, not what was served.** On a
university network the API serves subscribed articles too. A response whose
``coredata`` does not mark the article open access (an open-access article or
Elsevier's open archive) is a licensed copy. It is refused as
``entitlement_required`` and not kept, unless the plan has the licensed route
(``keep_licensed``): then it is returned marked ``licensed``, with a
subscription access basis, and the rights policy archives it without using it
(ADR-0031). The rights decision has the last word either way: the licence the
record names (``openaccessUserLicense``) is passed to it, in the short form the
rules compare.

**It also serves the licensed route** (``licensed_tdm``): the fetcher asks it on
that route for papers no open route may fetch.

**Full text, or nothing.** Without entitlement the API answers ``200`` with the
record and no article. A response with neither an article body nor a scan's text
is refused rather than stored as a paper.

**Each request goes through the site gate**, like the open-access resolver's, so
the budget it spends is api.elsevier.com's and is spent only when it asks; a
ceiling named for that host (``LAB_ACQUISITION_SITE_HOURLY_CAPS``) applies too.
The key goes in a header, to that host only, and never into a URL or a log.
"""

from __future__ import annotations

import re
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any, ClassVar
from urllib.parse import quote
from xml.etree import ElementTree

import httpx

from lab_assistant.adapters.connectors.base import make_response
from lab_assistant.adapters.connectors.scholarly import _bot_wall, _HttpConnector, map_http_error
from lab_assistant.contracts.connector import (
    AcquisitionRequest,
    CompiledQuery,
    ConnectorCapabilities,
    ConnectorOperation,
    Cursor,
    DiscoveryRequest,
    Identifier,
    IdentifierScheme,
    RatePolicy,
    RawAcquisition,
    RawPage,
    SiteGate,
)
from lab_assistant.contracts.errors import ErrorClass, LabAssistantError
from lab_assistant.contracts.parsing import ELSEVIER_ARTICLE_XML
from lab_assistant.policy.rights import short_licence

__all__ = ["ELSEVIER_DOI_PREFIXES", "ElsevierArticleConnector", "article_facts"]

#: DOI prefixes whose articles Elsevier serves: its own, and the society journals
#: it publishes, as pacq found them answered by the API (J. Dairy Sci., J. Food
#: Prot., J. Biol. Chem., J. Nutr. among them).
ELSEVIER_DOI_PREFIXES = frozenset(
    {
        "10.1016",
        "10.1006",
        "10.1053",
        "10.1054",
        "10.1067",
        "10.1078",
        "10.1157",
        "10.3168",
        "10.4315",
        "10.1074",
        "10.3945",
    }
)

#: The least text of the article itself (outside its abstract, captions and
#: references) that is a paper rather than a stub. pacq's measure: the shortest real
#: document in the lab's corpus, a conference abstract published as an article, has
#: 462; a stub has none, however long its record and references run.
MIN_ARTICLE_CHARACTERS = 200

#: What holds no article text, whatever paragraphs are found inside it.
_NOT_ARTICLE = frozenset(
    {"abstract", "coredata", "bibliography", "keywords", "head", "simple-head", "caption"}
)

_HOST = "api.elsevier.com"
_WHITESPACE = re.compile(r"\s+")


def _local(tag: Any) -> str:
    return tag.rsplit("}", 1)[-1].lower() if isinstance(tag, str) else ""


@dataclass(frozen=True, slots=True)
class ArticleFacts:
    """What a response's own record and contents say about it."""

    doi: str | None
    open_access: bool
    licence: str | None
    full_text: bool


def article_facts(content: bytes) -> ArticleFacts:
    """Read an article API response: is it open access, and is the article in it?"""
    try:
        root = ElementTree.fromstring(content)
    except ElementTree.ParseError as exc:
        raise LabAssistantError(f"Elsevier's answer is not XML: {exc}").with_class(
            ErrorClass.INVALID_CONTENT
        ) from exc
    coredata = next((child for child in root if _local(child.tag) == "coredata"), None)
    record = (
        {_local(child.tag): (child.text or "").strip() for child in coredata}
        if coredata is not None
        else {}
    )
    open_access = (
        record.get("openaccess") == "1"
        or record.get("openaccessarticle", "").lower() == "true"
        or record.get("openarchivearticle", "").lower() == "true"
    )
    original = next((e for e in root.iter() if _local(e.tag) == "originaltext"), None)
    return ArticleFacts(
        doi=record.get("doi") or None,
        open_access=open_access,
        licence=record.get("openaccessuserlicense") or None,
        full_text=_article_characters(original) >= MIN_ARTICLE_CHARACTERS,
    )


def _article_characters(element: ElementTree.Element | None) -> int:
    """Characters of the article's own paragraphs, or of a scan's recognised text."""
    if element is None or _local(element.tag) in _NOT_ARTICLE:
        return 0
    if _local(element.tag) in {"para", "simple-para", "rawtext"}:
        return len(_WHITESPACE.sub(" ", "".join(element.itertext())).strip())
    return sum(_article_characters(child) for child in element)


@dataclass
class ElsevierArticleConnector(_HttpConnector):
    """Elsevier's article retrieval API: open-access full text, and licensed copies to archive."""

    connector_id: str = "elsevier"
    connector_version: str = "1.0.0"
    base_url: str = "https://api.elsevier.com/content/article"
    #: Asks through the site gate, so its budget is spent only when it asks.
    paces_sites: ClassVar[bool] = True
    #: Asked on the licensed route too, for a copy this network's subscription serves.
    serves_licensed: ClassVar[bool] = True
    #: One publisher's API: asked on the open-repository and licensed routes.
    asked_on_open_access_api: ClassVar[bool] = False

    @property
    def capabilities(self) -> ConnectorCapabilities:
        return ConnectorCapabilities(
            connector_id=self.connector_id,
            connector_version=self.connector_version,
            resource_kinds=frozenset({"article"}),
            operations=frozenset({ConnectorOperation.ACQUIRE}),
            query_schema_id=None,
            output_schema_id="elsevier-article-xml/1",
            pagination_modes=frozenset(),
            supports_bulk_snapshot=False,
            supports_incremental_cursor=False,
            content_formats=frozenset({ELSEVIER_ARTICLE_XML}),
            identifier_schemes=frozenset({IdentifierScheme.DOI}),
            terms_url="https://dev.elsevier.com/tecdoc_text_mining.html",
            # pacq's measure: a 429 on the second request of a two-paper run at
            # full speed; none at one request every six seconds, 400 an hour.
            rate_policy=RatePolicy(
                requests_per_second=1 / 6, burst=1, max_concurrent=1, max_per_hour=400
            ),
            required_secret_names=frozenset({"ELSEVIER_API_KEY"}),
            owner="platform",
        )

    @staticmethod
    def serves(identifiers: tuple[Identifier, ...], publisher: str | None) -> str | None:
        """The DOI to ask for, when the paper is Elsevier's; ``None`` otherwise."""
        doi = next((i.value for i in identifiers if i.scheme is IdentifierScheme.DOI), None)
        if not doi:
            return None
        if publisher and "elsevier" in publisher.lower():
            return doi
        return doi if doi.split("/", 1)[0] in ELSEVIER_DOI_PREFIXES else None

    async def compile_query(self, scope_payload: dict[str, Any]) -> CompiledQuery:
        raise LabAssistantError("Elsevier's article API does not perform discovery").with_class(
            ErrorClass.INVALID_QUERY
        )

    async def discover(self, request: DiscoveryRequest) -> AsyncIterator[RawPage]:
        raise LabAssistantError("Elsevier's article API does not perform discovery").with_class(
            ErrorClass.INVALID_QUERY
        )
        yield  # pragma: no cover

    async def resolve(self, identifiers: list[Identifier]) -> AsyncIterator[RawPage]:
        raise LabAssistantError("Elsevier's article API resolves nothing here").with_class(
            ErrorClass.INVALID_QUERY
        )
        yield  # pragma: no cover

    async def changes(self, cursor: Cursor) -> AsyncIterator[RawPage]:
        raise LabAssistantError("Elsevier's article API has no change feed").with_class(
            ErrorClass.INVALID_QUERY
        )
        yield  # pragma: no cover

    async def acquire(
        self, request: AcquisitionRequest, *, gate: SiteGate | None = None
    ) -> RawAcquisition:
        doi = self.serves(request.identifiers, request.publisher)
        if doi is None:
            raise LabAssistantError(
                "not an Elsevier paper: its article API was not asked",
                context={"not_served": True},
            ).with_class(ErrorClass.NOT_FOUND)
        if not self.api_key:
            raise LabAssistantError(
                "Elsevier's article API needs LAB_ELSEVIER_API_KEY", context={"host": _HOST}
            ).with_class(ErrorClass.AUTHENTICATION_REQUIRED)
        url = f"{self.base_url}/doi/{quote(doi, safe='/()')}"
        if gate is not None:
            await gate.enter(_HOST, policy=self.capabilities.rate_policy)
        client = self.client or httpx.AsyncClient(timeout=self.timeout_seconds)
        owns = self.client is None
        try:
            response = await client.get(
                url,
                params={"view": "FULL"},
                headers={**self._headers("text/xml"), "X-ELS-APIKey": self.api_key},
            )
        except httpx.TimeoutException as exc:
            if gate is not None:
                await gate.leave(_HOST)
            raise LabAssistantError(
                "timeout contacting Elsevier's article API", context={"host": _HOST}
            ).with_class(ErrorClass.TIMEOUT) from exc
        except httpx.HTTPError as exc:
            if gate is not None:
                await gate.leave(_HOST)
            raise LabAssistantError(
                f"transport error contacting Elsevier's article API: {type(exc).__name__}",
                context={"host": _HOST},
            ).with_class(ErrorClass.SOURCE_UNAVAILABLE) from exc
        finally:
            if owns:
                await client.aclose()
        status = response.status_code
        retry_after = response.headers.get("retry-after")
        pushed_back = status == 429 or _bot_wall(response)
        if gate is not None:
            await gate.leave(
                _HOST,
                pushed_back=pushed_back,
                succeeded=status == 200,
                retry_after_seconds=int(retry_after)
                if retry_after and retry_after.isdigit()
                else None,
            )
        if status != 200:
            error = map_http_error(status, retry_after=retry_after)
            error.context.setdefault("host", _HOST)
            error.context.setdefault("http_status", status)
            raise error
        if len(response.content) > request.max_bytes:
            raise LabAssistantError(
                f"content of {len(response.content)} bytes exceeds the limit",
                context={"host": _HOST},
            ).with_class(ErrorClass.TOO_LARGE)
        facts = article_facts(response.content)
        # Served because this network is entitled, not because it is open: kept
        # only when the plan may archive a licensed copy, and then only archived.
        licensed = not facts.open_access
        if licensed and not request.keep_licensed:
            raise LabAssistantError(
                "Elsevier's record does not mark this article open access; it is not kept",
                context={"host": _HOST},
            ).with_class(ErrorClass.ENTITLEMENT_REQUIRED)
        if not facts.full_text:
            raise LabAssistantError(
                "Elsevier answered with the record and no article text",
                context={"host": _HOST},
            ).with_class(ErrorClass.ENTITLEMENT_REQUIRED)
        source = f"{url}?view=FULL"
        return RawAcquisition(
            response=make_response(
                method="GET",
                url_redacted=self._redact(source),
                status=status,
                body=b"",
                headers={"content-type": ELSEVIER_ARTICLE_XML},
            ),
            content=response.content,
            declared_media_type=ELSEVIER_ARTICLE_XML,
            licence_expression=short_licence(facts.licence),
            access_basis=(
                "elsevier_article_api_subscription"
                if licensed
                else "elsevier_article_api_open_access"
            ),
            source_url_redacted=self._redact(source),
            embedded_identifiers=tuple(request.identifiers),
            licensed=licensed,
        )
