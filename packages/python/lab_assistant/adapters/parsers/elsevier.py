"""Elsevier full-text XML parser.

Elsevier's article API serves its full text as XML in its own format, not JATS:
a ``coredata`` record, then the article as ``ce:`` elements (``ce:section``,
``ce:section-title``, ``ce:para``, CALS tables, ``ce:bibliography``) inside
``originalText``. Parsed as what it is, a paper keeps the section names its
authors gave it, which a PDF's text layer only lets a parser guess at.

What this keeps from pacq, which read 975 of these documents before this did:

* **Namespaces are ignored.** The same corpus arrives as ``ja:`` journal
  articles and ``bk:`` book chapters, with ``ce:`` elements inside both and
  prefixes that vary by decade. Elements are matched on local names.
* **Figures and tables live apart from the text.** Elsevier keeps them in a
  ``ce:floats`` block ahead of the article, and a paragraph cites one with a
  ``ce:float-anchor``. Each is placed after the paragraph that first cites it,
  and those nobody cited after the body, so none is lost or met twice.
* **A scanned paper has no paragraphs**, only the publisher's recognised text
  (``xocs:rawtext``). It is broken into paragraphs, and the result says it was.

As in the JATS parser, a section carries no text of its own (its paragraphs do),
and the reference list is not focal, so it can never supply evidence for a claim
about the paper itself. In this format references are always apart from the text,
so the quality metric for their separation fails only for a scan, where they are
not; a paper with no reference list (an editorial) is not degraded for it.
Standard-library ``xml.etree`` only (ADR-0011).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any
from xml.etree import ElementTree

from lab_assistant.adapters.parsers.jats import JatsParser
from lab_assistant.contracts.parsing import (
    ELSEVIER_ARTICLE_XML,
    NodeKind,
    ParserProfile,
    ParserResult,
    RenditionDocument,
    RenditionNode,
    SourceCoordinates,
    TableCell,
)

__all__ = ["ElsevierParser"]

_WHITESPACE = re.compile(r"\s+")
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+(?=[A-Z])")
_PARAGRAPHS = frozenset({"para", "simple-para"})
_FLOATS = frozenset({"figure", "table", "textbox", "e-component"})
#: What holds an article's parts, whatever the document type calls it.
_ARTICLE_PARTS = frozenset({"body", "head", "simple-head", "sections"})
#: Parts read elsewhere, or not the paper's text: never walked as body.
_NOT_BODY = frozenset(
    {
        "label",
        "section-title",
        "title",
        "subtitle",
        "floats",
        "footnote",
        "acknowledgment",
        "bibliography",
        "appendices",
        "head",
        "simple-head",
        "item-info",
        "info",
        "author-group",
        "keywords",
        "abstract",
        "tail",
        "simple-tail",
    }
)
#: Abstracts that are not the authors' summary of the paper.
_NOT_THE_ABSTRACT = frozenset({"graphical", "author-highlights", "editor-highlights", "teaser"})
#: Words per paragraph when a scan's text, which has none, is divided.
_SCAN_PARAGRAPH_WORDS = 160
_XML_LANG = "{http://www.w3.org/XML/1998/namespace}lang"


def _local(tag: Any) -> str:
    # A comment's or processing instruction's tag is a function, not a name.
    return tag.rsplit("}", 1)[-1].lower() if isinstance(tag, str) else ""


def _shown(element: ElementTree.Element) -> bool:
    """Whether an element is in the online version of the article.

    Elsevier can keep two versions of a passage: ``view="extended"`` online and
    ``view="compact-standard"`` in print. Read both, a paper says it twice; 175 of
    the 615 documents in the lab's corpus do this.
    """
    return not element.get("view", "all").startswith("compact")


def _shown_children(element: ElementTree.Element) -> list[ElementTree.Element]:
    return [child for child in element if _shown(child)]


def _child(element: ElementTree.Element | None, *names: str) -> ElementTree.Element | None:
    if element is None:
        return None
    return next((child for child in _shown_children(element) if _local(child.tag) in names), None)


def _plain(element: ElementTree.Element | None) -> str:
    if element is None:
        return ""
    return _WHITESPACE.sub(" ", "".join(element.itertext())).strip()


def _inline(
    element: ElementTree.Element | None,
    cited: list[str] | None = None,
    carried: list[ElementTree.Element] | None = None,
) -> str:
    """An element's running text, as a reader sees it.

    Inline formatting and cross-references are flattened into the run. A float
    anchor is collected into ``cited`` and a float carried inside the paragraph
    into ``carried``, for placing after it; a footnote is not the paragraph's text.
    """
    if element is None:
        return ""
    parts: list[str] = [element.text or ""]
    for child in element:
        name = _local(child.tag)
        if not _shown(child):
            pass
        elif name == "float-anchor":
            if cited is not None:
                cited.append(child.get("refid", ""))
        elif name in {"footnote", "inline-figure"}:
            pass
        elif name == "display":
            for part in child:
                if _local(part.tag) == "formula":
                    parts.append(f" {_plain(part)} ")
                elif carried is not None:
                    carried.append(part)
        elif name in _FLOATS:
            if carried is not None:
                carried.append(child)
        else:
            parts.append(_inline(child, cited, carried))
        parts.append(child.tail or "")
    return _WHITESPACE.sub(" ", "".join(parts)).strip()


def _heading(label: str, title: str) -> str | None:
    """A heading as printed: its number, then its name."""
    if label and title and not title.startswith(label):
        return f"{label} {title}"
    return title or label or None


@dataclass
class ElsevierParser:
    parser_id: str = "elsevier-etree"
    parser_version: str = "1.0.0"

    def supports(self, media_type: str) -> bool:
        return media_type == ELSEVIER_ARTICLE_XML

    def parse(
        self,
        content: bytes,
        *,
        profile: ParserProfile,
        media_type: str,
        hints: dict[str, Any] | None = None,
    ) -> ParserResult:
        reader = _Reader(ElementTree.fromstring(content))
        nodes = reader.read()
        document = RenditionDocument(
            format="elsevier",
            language=reader.metadata.get("language"),
            nodes=tuple(nodes),
            metadata_observed=reader.metadata,
            quality=JatsParser._metrics(
                nodes, warnings=reader.warnings, has_references=not reader.scanned
            ),
        )
        return ParserResult(
            rendition=document,
            parser_id=self.parser_id,
            parser_version=self.parser_version,
            warnings=tuple(reader.warnings),
        )


@dataclass
class _Reader:
    root: ElementTree.Element
    warnings: list[str] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)
    #: The text is a scan's recognised text, references and all, in one run.
    scanned: bool = False
    counters: dict[str, int] = field(
        default_factory=lambda: {"sec": 0, "p": 0, "tbl": 0, "fig": 0, "ref": 0, "list": 0}
    )
    floats: dict[str, ElementTree.Element] = field(default_factory=dict)
    unanchored: list[ElementTree.Element] = field(default_factory=list)
    placed: set[int] = field(default_factory=set)

    def read(self) -> list[RenditionNode]:
        coredata = _child(self.root, "coredata")
        self.metadata = self._metadata(coredata)
        original = next((e for e in self.root.iter() if _local(e.tag) == "originaltext"), None)
        article = next(
            (
                element
                for element in (original if original is not None else self.root).iter()
                if any(_local(child.tag) in _ARTICLE_PARTS for child in element)
            ),
            None,
        )
        if article is not None and article.get(_XML_LANG):
            self.metadata.setdefault("language", article.get(_XML_LANG))
        for holder in article.iter() if article is not None else ():
            if _local(holder.tag) != "floats":
                continue
            for item in _shown_children(holder):
                if item.get("id"):
                    self.floats.setdefault(item.get("id", ""), item)
                else:
                    self.unanchored.append(item)

        nodes: list[RenditionNode] = []
        title = self.metadata.get("title")
        if title:
            nodes.append(
                RenditionNode(
                    node_id="title",
                    kind=NodeKind.TITLE,
                    text=title,
                    coordinates=SourceCoordinates(kind="elsevier", element_path="coredata/title"),
                )
            )
        abstract = self._abstract(article, coredata)
        if abstract:
            nodes.append(
                RenditionNode(
                    node_id="abstract",
                    kind=NodeKind.ABSTRACT,
                    text=abstract,
                    label="Abstract",
                    coordinates=SourceCoordinates(kind="elsevier", element_path="head/abstract"),
                )
            )

        # A journal article keeps its text in ``body``; a book chapter keeps its
        # ``sections`` directly, beside its head and tail.
        body = _child(article, "body")
        if body is None:
            body = article
        body_nodes = self._block(body, path="body", level=1) if body is not None else []
        if not any(n.kind is NodeKind.PARAGRAPH for top in body_nodes for n in top.walk()):
            scanned = self._scanned()
            if scanned:
                self.scanned = True
                self.warnings.append(
                    "scanned paper: its text is the publisher's recognition of the page images"
                )
                body_nodes.extend(scanned)
            else:
                self.warnings.append("no article body: this is metadata or an abstract-only record")
        nodes.extend(body_nodes)
        # Floats no paragraph cited still belong to the paper.
        nodes.extend(self._place([*self.floats.values(), *self.unanchored], path="floats", level=1))

        appendices = self._first(article, "appendices")
        if appendices is not None:
            nodes.extend(self._block(appendices, path="appendices", level=1))
        references = self._references(self._first(article, "bibliography"))
        if references is not None:
            nodes.append(references)
        return nodes

    @staticmethod
    def _first(element: ElementTree.Element | None, name: str) -> ElementTree.Element | None:
        if element is None:
            return None
        return next((e for e in element.iter() if _local(e.tag) == name), None)

    # ── metadata ──────────────────────────────────────────────────────────

    def _metadata(self, coredata: ElementTree.Element | None) -> dict[str, Any]:
        metadata: dict[str, Any] = {}
        if coredata is None:
            return metadata
        values = {_local(child.tag): _plain(child) for child in coredata}
        if values.get("title"):
            metadata["title"] = values["title"]
        if values.get("publicationname"):
            metadata["journal"] = values["publicationname"]
        if values.get("coverdate"):
            metadata["year"] = values["coverdate"][:4]
        identifiers = {
            key: values[source]
            for key, source in (("doi", "doi"), ("pii", "pii"))
            if values.get(source)
        }
        pubmed = _child(self.root, "pubmed-id")
        if pubmed is not None and _plain(pubmed):
            identifiers["pmid"] = _plain(pubmed)
        if identifiers:
            metadata["identifiers"] = identifiers
        if values.get("openaccessuserlicense"):
            metadata["licence"] = values["openaccessuserlicense"]
        return metadata

    def _abstract(
        self, article: ElementTree.Element | None, coredata: ElementTree.Element | None
    ) -> str:
        """The authors' abstract; the record's description when the article has none."""
        head = _child(article, "head", "simple-head")
        abstracts = (
            [e for e in head.iter() if _local(e.tag) == "abstract"] if head is not None else []
        )
        # An Element's truth value is deprecated and misleading; test for None.
        chosen = next((a for a in abstracts if a.get("class") == "author"), None)
        if chosen is None:
            chosen = next((a for a in abstracts if a.get("class") not in _NOT_THE_ABSTRACT), None)
        if chosen is not None:
            paragraphs = [
                _inline(element) for element in chosen.iter() if _local(element.tag) in _PARAGRAPHS
            ]
            text = " ".join(part for part in paragraphs if part)
            if text:
                return text
        description = _child(coredata, "description")
        text = _plain(description)
        return re.sub(r"^abstract\s*", "", text, flags=re.IGNORECASE) if text else ""

    # ── the body ─────────────────────────────────────────────────────────

    def _block(self, element: ElementTree.Element, *, path: str, level: int) -> list[RenditionNode]:
        nodes: list[RenditionNode] = []
        for child in _shown_children(element):
            name = _local(child.tag)
            if name in {"section", "appendix"}:
                nodes.append(self._section(child, path=path, level=level))
            elif name in _PARAGRAPHS:
                nodes.extend(self._paragraph(child, path=path, level=level))
            elif name == "list":
                listed = self._list(child, path=path, level=level)
                if listed is not None:
                    nodes.append(listed)
            elif name == "def-list":
                listed = self._definitions(child, path=path, level=level)
                if listed is not None:
                    nodes.append(listed)
            elif name in _FLOATS:
                nodes.extend(self._place([child], path=path, level=level))
            elif name == "display":
                nodes.extend(
                    self._place(
                        [part for part in child if _local(part.tag) != "formula"],
                        path=path,
                        level=level,
                    )
                )
            elif name in _NOT_BODY:
                continue
            else:
                # A wrapper (``ce:sections``, a textbox's body): what is inside counts.
                nodes.extend(self._block(child, path=path, level=level))
        return nodes

    def _section(self, element: ElementTree.Element, *, path: str, level: int) -> RenditionNode:
        self.counters["sec"] += 1
        node_id = f"sec-{self.counters['sec']}"
        title = _inline(_child(element, "section-title"))
        heading = _heading(_plain(_child(element, "label")), title)
        children = self._block(element, path=f"{path}/section[{node_id}]", level=level + 1)
        return RenditionNode(
            node_id=node_id,
            kind=NodeKind.SECTION,
            #: A section carries no text of its own: its paragraphs do.
            text="",
            label=heading,
            title=title or heading,
            level=level,
            children=tuple(children),
            coordinates=SourceCoordinates(kind="elsevier", element_path=f"{path}/section"),
        )

    def _paragraph(
        self, element: ElementTree.Element, *, path: str, level: int
    ) -> list[RenditionNode]:
        cited: list[str] = []
        carried: list[ElementTree.Element] = []
        text = _inline(element, cited, carried)
        nodes: list[RenditionNode] = []
        if text:
            self.counters["p"] += 1
            nodes.append(
                RenditionNode(
                    node_id=f"p-{self.counters['p']}",
                    kind=NodeKind.PARAGRAPH,
                    text=text,
                    level=level,
                    coordinates=SourceCoordinates(kind="elsevier", element_path=f"{path}/para"),
                )
            )
        # A list inside a paragraph is part of its text, read inline above.
        anchored = [self.floats[refid] for refid in cited if refid in self.floats]
        nodes.extend(self._place([*anchored, *carried], path=path, level=level))
        return nodes

    def _list(self, element: ElementTree.Element, *, path: str, level: int) -> RenditionNode | None:
        items: list[RenditionNode] = []
        for item in _shown_children(element):
            if _local(item.tag) != "list-item":
                continue
            label = _plain(_child(item, "label"))
            text = " ".join(_inline(part) for part in item if _local(part.tag) != "label").strip()
            if not text:
                continue
            self.counters["p"] += 1
            items.append(
                RenditionNode(
                    node_id=f"li-{self.counters['p']}",
                    kind=NodeKind.LIST_ITEM,
                    text=f"{label} {text}".strip() if label and label != "•" else text,
                    level=level + 1,
                )
            )
        if not items:
            return None
        self.counters["list"] += 1
        return RenditionNode(
            node_id=f"list-{self.counters['list']}",
            kind=NodeKind.LIST,
            children=tuple(items),
            level=level,
            coordinates=SourceCoordinates(kind="elsevier", element_path=f"{path}/list"),
        )

    def _definitions(
        self, element: ElementTree.Element, *, path: str, level: int
    ) -> RenditionNode | None:
        """A nomenclature or glossary, as one item per term."""
        items: list[RenditionNode] = []
        term = ""
        for part in element:
            name = _local(part.tag)
            if name == "def-term":
                term = _inline(part)
            elif name == "def-description":
                description = " ".join(_inline(p) for p in part).strip() or _plain(part)
                text = f"{term} — {description}".strip(" —") if term else description
                term = ""
                if not text:
                    continue
                self.counters["p"] += 1
                items.append(
                    RenditionNode(
                        node_id=f"li-{self.counters['p']}",
                        kind=NodeKind.LIST_ITEM,
                        text=text,
                        level=level + 1,
                    )
                )
        if not items:
            return None
        self.counters["list"] += 1
        return RenditionNode(
            node_id=f"list-{self.counters['list']}",
            kind=NodeKind.LIST,
            label=_plain(_child(element, "section-title")) or None,
            children=tuple(items),
            level=level,
            coordinates=SourceCoordinates(kind="elsevier", element_path=f"{path}/def-list"),
        )

    def _scanned(self) -> list[RenditionNode]:
        raw = next((e for e in self.root.iter() if _local(e.tag) == "rawtext"), None)
        text = _WHITESPACE.sub(" ", raw.text or "").strip() if raw is not None else ""
        if not text:
            return []
        paragraphs: list[str] = []
        chunk: list[str] = []
        for sentence in _SENTENCE_END.split(text):
            chunk.append(sentence)
            if sum(len(part.split()) for part in chunk) >= _SCAN_PARAGRAPH_WORDS:
                paragraphs.append(" ".join(chunk))
                chunk = []
        if chunk:
            paragraphs.append(" ".join(chunk))
        nodes = []
        for paragraph in paragraphs:
            self.counters["p"] += 1
            nodes.append(
                RenditionNode(
                    node_id=f"p-{self.counters['p']}",
                    kind=NodeKind.PARAGRAPH,
                    text=paragraph,
                    level=1,
                    coordinates=SourceCoordinates(kind="elsevier", element_path="rawtext"),
                )
            )
        return nodes

    # ── figures and tables ───────────────────────────────────────────────

    def _place(
        self, items: list[ElementTree.Element], *, path: str, level: int
    ) -> list[RenditionNode]:
        """Each float once, wherever it is first met."""
        nodes: list[RenditionNode] = []
        for item in items:
            if id(item) in self.placed:
                continue
            self.placed.add(id(item))
            name = _local(item.tag)
            if name == "table" and _child(item, "tgroup") is not None:
                nodes.append(self._table(item, path=path, level=level))
            elif name in {"figure", "table"}:
                figure = self._figure(item, path=path, level=level)
                if figure is not None:
                    nodes.append(figure)
            elif name == "textbox":
                nodes.extend(self._block(item, path=f"{path}/textbox", level=level))
            # A supplementary file (``e-component``) is not in the XML.
        return nodes

    def _caption(self, item: ElementTree.Element) -> str:
        """Every caption a float has (some carry one per language), and its legend."""
        texts = [
            " ".join(_inline(p) for p in caption if _local(p.tag) in _PARAGRAPHS)
            or _inline(caption)
            for caption in item
            if _local(caption.tag) == "caption"
        ]
        legend = _child(item, "legend")
        if legend is not None:
            texts.append(_plain(legend))
        return _WHITESPACE.sub(" ", " ".join(text for text in texts if text)).strip()

    def _figure(self, item: ElementTree.Element, *, path: str, level: int) -> RenditionNode | None:
        label = _plain(_child(item, "label"))
        caption = self._caption(item)
        if not caption and not label:
            return None
        self.counters["fig"] += 1
        node_id = f"fig-{self.counters['fig']}"
        text = _heading(label, caption) or ""
        return RenditionNode(
            node_id=node_id,
            kind=NodeKind.FIGURE,
            text=text,
            label=label or item.get("id"),
            level=level,
            children=(
                (
                    RenditionNode(
                        node_id=f"{node_id}-caption", kind=NodeKind.FIGURE_CAPTION, text=text
                    ),
                )
                if text
                else ()
            ),
            coordinates=SourceCoordinates(kind="elsevier", element_path=f"{path}/figure"),
        )

    def _table(self, item: ElementTree.Element, *, path: str, level: int) -> RenditionNode:
        self.counters["tbl"] += 1
        table_id = f"tbl-{self.counters['tbl']}"
        label = _plain(_child(item, "label"))
        caption = _heading(label, self._caption(item)) or ""
        cells: list[TableCell] = []
        row_index = 0
        for group in item.iter():
            if _local(group.tag) != "tgroup":
                continue
            columns = [c.get("colname", "") for c in group if _local(c.tag) == "colspec"]
            for section in group:
                part = _local(section.tag)
                if part not in {"thead", "tbody", "tfoot"}:
                    continue
                for row in section:
                    if _local(row.tag) != "row":
                        continue
                    column_index = 0
                    for entry in row:
                        if _local(entry.tag) != "entry":
                            continue
                        span = _column_span(entry, columns)
                        down = entry.get("morerows", "")
                        cells.append(
                            TableCell(
                                node_id=f"{table_id}/r{row_index}c{column_index}",
                                row=row_index,
                                column=column_index,
                                row_span=int(down) + 1 if down.isdigit() else 1,
                                column_span=span,
                                is_header=part == "thead",
                                text=_inline(entry),
                                coordinates=SourceCoordinates(
                                    kind="elsevier",
                                    element_path=f"{path}/table[{table_id}]/row[{row_index}]",
                                ),
                            )
                        )
                        column_index += span
                    row_index += 1
        children: list[RenditionNode] = []
        if caption:
            children.append(
                RenditionNode(
                    node_id=f"{table_id}-caption", kind=NodeKind.TABLE_CAPTION, text=caption
                )
            )
        notes = [part for part in item if _local(part.tag) == "table-footnote"]
        for index, note in enumerate(notes):
            text = _plain(note)
            if text:
                children.append(
                    RenditionNode(
                        node_id=f"{table_id}-fn{index}", kind=NodeKind.TABLE_FOOTNOTE, text=text
                    )
                )
        return RenditionNode(
            node_id=table_id,
            kind=NodeKind.TABLE,
            text="",
            label=label or item.get("id"),
            title=caption or None,
            level=level,
            children=tuple(children),
            cells=tuple(cells),
            coordinates=SourceCoordinates(kind="elsevier", element_path=f"{path}/table"),
        )

    # ── references ───────────────────────────────────────────────────────

    def _references(self, bibliography: ElementTree.Element | None) -> RenditionNode | None:
        if bibliography is None:
            return None
        references: list[RenditionNode] = []
        for element in bibliography.iter():
            if _local(element.tag) != "bib-reference":
                continue
            label = _plain(_child(element, "label"))
            printed = _child(element, "source-text")
            body = _plain(printed) if printed is not None else ""
            if not body:
                body = " ".join(
                    _plain(part) for part in element if _local(part.tag) != "label"
                ).strip()
            text = f"{label} {body}".strip() if label and not body.startswith(label) else body
            if not text:
                continue
            self.counters["ref"] += 1
            references.append(
                RenditionNode(
                    node_id=f"ref-{self.counters['ref']}",
                    kind=NodeKind.REFERENCE,
                    text=text,
                    #: Not focal: a claim about the focal study cannot cite this.
                    is_focal=False,
                )
            )
        if not references:
            return None
        return RenditionNode(
            node_id="ref-list",
            kind=NodeKind.REFERENCE_LIST,
            label="References",
            children=tuple(references),
            coordinates=SourceCoordinates(kind="elsevier", element_path="tail/bibliography"),
            is_focal=False,
        )


def _column_span(entry: ElementTree.Element, columns: list[str]) -> int:
    """How many columns a CALS entry spans, from its ``namest`` and ``nameend``."""
    start, end = entry.get("namest"), entry.get("nameend")
    if start in columns and end in columns:
        return max(1, columns.index(end) - columns.index(start) + 1)
    return 1
