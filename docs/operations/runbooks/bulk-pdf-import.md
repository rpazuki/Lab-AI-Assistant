Status: active
Owner: steward + operator
Last verified: 2026-12-04
Source of truth: `packages/python/lab_assistant/application/bulk_import.py`,
`packages/python/lab_assistant/adapters/pacq_ledger.py`

# Runbook: importing a folder of PDFs

**Symptom.** Acquisitions are waiting for a person (`assisted` or `failed` on the
Collections page), and someone has the papers as PDFs — a library download, a
colleague's folder — rather than one at a time.

## Two ways in, one path

* **In the browser:** Collections → *Import many PDFs*. Drop the files, give the access
  basis and an attestation, then *Check matches* (stores nothing) and *Import*.
  A file that did not match can be assigned to a waiting acquisition right there.
* **On the server**, for a large folder:

  ```bash
  sudo docker compose -p lab-assistant -f docker-compose.yml -f infra/compose/docker-compose.prod.yml \
    run --rm -v /path/to/pdfs:/import:ro api \
    lab acquisition import-folder /import --workspace rlalab --actor <user-id> \
      --attestation "Downloaded through the Imperial library subscription." --dry-run
  ```

  Read the report, then run it again without `--dry-run`. Folders larger than 200
  files are sent in batches of 200; the exit status is non-zero if any file was
  rejected.

Both use the same service, and every import is an assisted upload in every respect:
rights decision, integrity and malware checks, identity check, then a parse task.

**A licensed copy is archived, not parsed**
([ADR-0031](../../architecture/adr/0031-licensed-copies-archived.md)). An access basis
naming a subscription or licence (the default, `institutional_subscription_copy`) keeps
the file and its rights decision, and nothing reads it: it is not searched and reaches
no model. Its plan becomes `archived`. For an open-access copy give
`--access-basis open_access_copy` (or that value in the browser form).

## From pacq's ledger

When the papers were fetched by pacq (the Papers_acquisition project), import from its
ledger rather than its folders. The ledger knows what a folder does not: the DOI each
file was fetched for, the licence it came under, and its open-access status.

```bash
lab acquisition import-ledger /path/to/pacq/state/ledger.sqlite --workspace rlalab \
  --actor <user-id> --attestation "Open-access copies fetched by pacq." --dry-run
```

* The ledger is opened **read-only**; pacq may be running.
* Only `open_access` files are read. The first line of the report says how many files
  in other classes (`licensed`) were left alone.
* A file is matched by the DOI it was fetched for, not by its name or first page.
* The **publisher's original bytes** are imported. pacq writes each PDF's DOI into it as
  bytes appended to the file; the ledger's checksum still covers the original, which is
  checked and imported without the appendix, so the identity check reads what the
  publisher sent and not pacq's claim about it. A file whose checksum no longer matches
  is `rejected`.
* A paper pacq fetched as Elsevier's XML is imported as that XML (`publisher_xml`), once
  it matches the ledger: it has its own parser, which keeps the paper's sections. Other
  XML is imported as the PDF pacq typeset from it (`typeset_from_xml`), or `skipped` when
  there is none. Papers already imported as typeset PDFs stay as they are.
* The licence pacq recorded goes into the rights decision, so a Creative Commons paper
  meets the open-licence rule. Where, how and when the file was fetched is kept on the
  asset as `metadata.source`.

Paths in the ledger are taken from pacq's project folder, the parent of `state/`; give
`--pacq-root` if the files have been moved. Running it again imports only what is still
waiting: a paper already acquired is reported `unmatched`, with its status.

## How a file is matched

By DOI, PMID or PMCID only — never by title — taken from the file name
(`10.1234_abc.pdf`, `PMID12345678.pdf`, `PMC9876543.pdf`) or, if the name says nothing,
from the PDF's metadata and **first page**. Later pages are never read: a reference list
is full of other papers' DOIs.

| Outcome | Meaning | What to do |
|---|---|---|
| `imported` | matched and accepted; parsing is queued | nothing |
| `archived` | matched and kept as a licensed copy; not parsed | nothing; an open-access copy needs `open_access_copy` |
| `blocked` | accepted, but the malware scan did not pass | see [Malware detected](malware-detected.md) |
| `unmatched` | no waiting acquisition has its identifiers; the detail says if its paper is already acquired | rename the file to its DOI, or assign it by hand in the browser |
| `skipped` | (ledger import only) nothing importable yet, such as XML with no PDF | nothing until a parser for it exists |
| `ambiguous` | it names several waiting works, or another file in the batch already took its acquisition | assign it by hand |
| `rejected` | a check refused it (rights, size, type, identity), or a ledger file is gone or changed | the detail says which; do not retry the same file blindly |

## Do not

**Do not import with a vague attestation.** It is recorded on every rights decision
this batch creates, and it is what someone will read when asking whether the lab was
entitled to the copy.

**Do not rename files to force a match.** A file named after the wrong DOI is attached
to the wrong work, and identity verification is the only thing between that and a
release.
