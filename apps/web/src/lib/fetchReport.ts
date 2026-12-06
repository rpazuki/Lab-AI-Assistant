/**
 * The fetch report's words: what each status means for Ask, what each answer a
 * source gave means, and what can be done about it.
 *
 * What a status or an outcome *is* comes from the status glossary
 * (`statuses.json`), so a chip and this page never disagree; this file adds only
 * what the report says beyond it: where the paper stands in Ask, and the next
 * step for each answer.
 */

import type { FetchReport, FetchStatusReport } from "@/types";

/** Report order and titles. */
export const STATUS_TITLES: Record<string, string> = {
  acquired: "Fetched",
  archived: "Archived (licensed copy)",
  partial: "Abstract only",
  assisted: "Waiting for an upload",
  planned: "Planned",
  unavailable: "Unavailable",
  failed: "Failed",
  unplanned: "Not planned",
};

/** Where a status leaves the paper in Ask. */
export function inAsk(status: FetchStatusReport): string {
  switch (status.status) {
    case "acquired":
      return "Its full text is in Ask.";
    case "archived":
      return "Its abstract is in Ask; the licensed copy is kept and not read.";
    case "partial":
      return "Only its abstract is in Ask, and answers say so.";
    case "assisted":
    case "failed":
    case "unavailable":
      return status.with_abstract === status.count
        ? "Only its abstract is in Ask."
        : status.with_abstract === 0
          ? "Nothing of it is in Ask: it has no abstract either."
          : `${status.with_abstract.toLocaleString()} have an abstract Ask can use; ` +
            `${(status.count - status.with_abstract).toLocaleString()} are not in Ask at all.`;
    case "planned":
      return "Being fetched, or waiting to be marked: see below.";
    default:
      return "";
  }
}

/** The latest answer, as a short label. */
export const OUTCOME_LABELS: Record<string, string> = {
  none: "No source was asked",
  acquired: "Fetched",
  already_available: "A file was already stored",
  not_found: "No source has a copy",
  metadata_only: "Described, no full text",
  rate_limited_retryable: "The site asked us to slow down",
  source_unavailable_retryable: "The source did not answer",
  authentication_required: "A sign-in was asked for",
  entitlement_required: "Needs a subscription",
  robots_or_policy_blocked: "The site forbids automated downloads",
  licence_not_permitted: "The licence does not allow keeping a copy",
  identity_mismatch: "A different paper came back",
  invalid_content: "A web page came back, not the file",
  malware_quarantined: "Quarantined by the malware scan",
  too_large: "Larger than the size limit",
  assisted_required: "Only an upload is left",
  failed_permanent: "An error retrying will not fix",
  cancelled: "Stopped",
};

/** What can be done about papers whose latest answer is this one. */
export const OUTCOME_ACTIONS: Record<string, string> = {
  none:
    "Their only routes were the licensed one, which serves Elsevier papers only, and an upload. " +
    "The current fetcher asks Europe PMC for every paper by its DOI or PMID: press Fetch " +
    "included papers once. What it does not find needs an upload.",
  acquired: "Nothing to do.",
  already_available: "Nothing to do: the stored file is used.",
  not_found:
    "No open copy is known anywhere the fetcher looks. Upload a copy the lab holds, or let the " +
    "abstract stand in.",
  metadata_only: "Upload a copy, or let the abstract stand in.",
  rate_limited_retryable:
    "Nothing: the site is asked again once it has rested, and Fetch included papers tries " +
    "these again.",
  source_unavailable_retryable: "Nothing: Fetch included papers tries these again.",
  authentication_required:
    "For Elsevier this usually means the API key is not entitled to the journal, or the " +
    "request did not come from the university's network. Check the key's entitlements with " +
    "Elsevier; otherwise upload a copy.",
  entitlement_required: "Upload a copy the lab is entitled to.",
  robots_or_policy_blocked:
    "The site's robots.txt or its refusals stop automated downloads, and they are respected. " +
    "Europe PMC often holds the same paper (the current fetcher asks it by DOI); otherwise " +
    "upload a copy.",
  licence_not_permitted: "Upload a copy the lab is entitled to keep.",
  identity_mismatch:
    "The file is not this paper. The current fetcher tries the routes again for the right copy; " +
    "if none has it, upload the right file.",
  invalid_content:
    "The link answered with a landing page or a script. The current fetcher follows the page's " +
    "own PDF link and asks Europe PMC by DOI, so press Fetch included papers; what still fails " +
    "needs an upload.",
  malware_quarantined: "Ask an admin to look at the quarantined file before anything else.",
  too_large: "Raise the size limit, or upload the file by hand.",
  assisted_required: "Upload a copy.",
  failed_permanent:
    "The site answered with an error (some answer a bot check with one). Upload a copy.",
  cancelled: "Press Fetch included papers to try again.",
};

/** Publishers by DOI prefix, for the prefixes a biology corpus meets most. */
export const PUBLISHERS: Record<string, string> = {
  "10.1002": "Wiley",
  "10.1007": "Springer",
  "10.1016": "Elsevier",
  "10.1017": "Cambridge University Press",
  "10.1021": "American Chemical Society",
  "10.1023": "Springer (Kluwer)",
  "10.1038": "Nature Portfolio",
  "10.1039": "Royal Society of Chemistry",
  "10.1042": "Portland Press",
  "10.1046": "Wiley (Blackwell)",
  "10.1073": "PNAS",
  "10.1074": "ASBMB",
  "10.1080": "Taylor & Francis",
  "10.1089": "Mary Ann Liebert",
  "10.1093": "Oxford University Press",
  "10.1099": "Microbiology Society",
  "10.1101": "Cold Spring Harbor (bioRxiv)",
  "10.1104": "American Society of Plant Biologists",
  "10.1111": "Wiley",
  "10.1126": "Science (AAAS)",
  "10.1128": "American Society for Microbiology",
  "10.1146": "Annual Reviews",
  "10.1155": "Hindawi",
  "10.1186": "BioMed Central",
  "10.1201": "CRC Press",
  "10.1263": "J-STAGE",
  "10.1271": "Japan Society for Bioscience",
  "10.1371": "PLOS",
  "10.1515": "De Gruyter",
  "10.1534": "Genetics Society of America",
  "10.1590": "SciELO",
  "10.3389": "Frontiers",
  "10.3390": "MDPI",
  "10.4014": "Korean Society for Microbiology",
  "10.5772": "IntechOpen",
  "10.11606": "Universidade de São Paulo",
};

/** What to do next for a status, from its counts. */
export function statusActions(status: FetchStatusReport, report: FetchReport): string[] {
  const n = (value: number) => value.toLocaleString();
  const actions: string[] = [];
  switch (status.status) {
    case "acquired":
      actions.push("Nothing to do: these are in Ask.");
      break;
    case "archived":
      actions.push(
        "They are kept under the subscription and not used until the steward decides how " +
          "licensed text may be searched (ADR-0031). Their abstracts stand in meanwhile.",
      );
      actions.push(
        "Europe PMC may hold an open copy of some: the next press of Fetch included papers " +
          "asks it once for each, and an open copy it finds goes into Ask.",
      );
      break;
    case "partial":
    case "assisted":
    case "failed":
    case "unavailable": {
      const withoutAbstract = status.count - status.with_abstract;
      if (status.status !== "partial" && withoutAbstract > 0) {
        actions.push(
          `Upload these first: ${n(withoutAbstract)} have no abstract either, so Ask cannot ` +
            "use them at all.",
        );
      }
      actions.push(
        "Upload full texts with Import many PDFs at once on Collections: it matches each file " +
          "to its paper by DOI or title.",
      );
      if (status.no_identifier > 0) {
        actions.push(
          `${n(status.no_identifier)} have neither a DOI nor a PMID, so no source can be asked ` +
            "for them; only an upload can bring them in.",
        );
      }
      if (status.status === "partial") {
        actions.push("Or let the abstract stand in: answers already say when they rely on one.");
      }
      break;
    }
    case "planned":
      if (report.planned.stale > 0) {
        actions.push(
          `${n(report.planned.stale)} finished fetching but still read "planned" ` +
            `(${n(report.planned.stale_with_file)} have their file stored). Press Fetch ` +
            "included papers: each is asked again, quickly, and marked for what it has.",
        );
      }
      if (report.planned.queued > 0) {
        actions.push(`${n(report.planned.queued)} are queued or being fetched now: wait for them.`);
      }
      if (report.planned.no_task > 0) {
        actions.push(
          `${n(report.planned.no_task)} have no fetch task. Press Fetch included papers.`,
        );
      }
      break;
    default:
      break;
  }
  return actions;
}

/** The publisher a DOI prefix belongs to, or the prefix when it is not one we know. */
export function publisherOf(prefix: string): string {
  return PUBLISHERS[prefix] ?? "—";
}
