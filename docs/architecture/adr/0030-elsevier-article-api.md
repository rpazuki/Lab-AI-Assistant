Status: proposed
Owner: technical owner + data steward
Last verified: 2026-12-04
Applies to: fetching Elsevier's open-access papers, and reading them

# ADR-0030: Elsevier's open-access papers come from its article API, as XML read in its own format

Proposed rather than accepted: the key is the data steward's to register, and
whether the open archive (free to read, under Elsevier's own licence) may be kept
is a rights decision this does not take.

## Context

Elsevier is the largest publisher in the lab's corpus, and its PDFs cannot be
fetched by a program: ScienceDirect answers a PDF request with a bot check, which
the site gate reads as a push-back, so its papers rest and then go to a person.
What Elsevier offers programs instead is its article API, which serves the full
text as XML. pacq, the tool that fetched the lab's corpus before this one, took
983 papers that way, 616 of them open access: the largest route it had.

That XML is not JATS. Its parser had nowhere to go: parsers are chosen by media
type, and `application/xml` meant JATS.

## Decision

**A connector for the article API (`elsevier`), registered only with a key**
(`LAB_ELSEVIER_API_KEY`) registered for this installation. It acquires and does
nothing else.

- **It asks only about Elsevier's papers**: the publisher discovery recorded, or a
  DOI prefix Elsevier serves (its own and the society journals it hosts, measured
  on pacq's corpus). Any other paper is declined *without a request*, as
  `not_served`, which the acquisition handler does not record as an attempt.
- **It goes through the site gate**, like the open-access resolver, so
  api.elsevier.com's budget is spent only when it asks: one request every six
  seconds and 400 an hour, pacq's measured pace.
- **Open access is what Elsevier's record says.** On a university network the API
  serves subscribed articles too. A response whose `coredata` does not mark the
  article open access (an open-access article or the open archive) is refused as
  `entitlement_required` and not kept; so is a record with no article text. The
  licence the record names goes to the rights decision, which has the last word.
  Amended by [ADR-0031](0031-licensed-copies-archived.md): with the steward's
  setting, a subscribed article is kept, archived and never read.

**Elsevier's XML has a media type of its own**, `application/vnd.elsevier.article+xml`
(`contracts/parsing.py`), detected by its root element, with its own parser
(`elsevier-etree`) and profile (`elsevier-default`, JATS's thresholds). The parser
keeps the paper's sections, places each figure and table after the paragraph that
first cites it, reads only the online version of a passage Elsevier keeps in two,
and reads a scanned paper from its recognised text, saying so.

**`acquisition/4`.** The fetcher's version moves, so papers the earlier fetcher
could not get are asked for again on the next press of Fetch included papers.

## Consequences

- Elsevier's open-access papers arrive with their own section names, which the
  answers cite; a PDF's text layer only lets a parser guess at them.
- Only papers whose rights decision permits keeping content reach the route: those
  discovery recorded under an open licence. The open archive (free to read, under
  Elsevier's user licence) is not fetched automatically until a steward adds a rule
  for that licence.
- Elsevier's 200-character limit on quoted text belongs to its text-mining licence
  for subscription content; an open-access article is under its own licence.
  Nothing here caps excerpts. Licensed Elsevier content is kept only as an archived
  copy that nothing reads (ADR-0031); before it is ever read, that limit needs a home
  in the rights decision.
- Files imported from pacq's ledger now come in as this XML where pacq holds it,
  rather than the PDF pacq typeset from it. Files already imported as typeset PDFs
  stay as they are.
- Figures are not in the XML; their captions are.

## Alternatives considered

**Content-sniffing inside the XML parser.** One media type, a parser that looks
inside. Rejected: the parse fingerprint is computed before the content is read,
and steward limits and profiles are kept per media type.

**Every paper offered to the API.** Rejected: at one request every six seconds,
every non-Elsevier paper would wait behind Elsevier's budget to be told no.

**pacq's typeset PDFs.** Rejected as the stored form: a rendering is derived, and
the XML it was made from is the publisher's own file.

## Revisit when

- the steward decides on the open archive or on licensed Elsevier content;
- another publisher's API is added, which is when "publisher API" may want its own
  route class rather than riding the open-repository route.
