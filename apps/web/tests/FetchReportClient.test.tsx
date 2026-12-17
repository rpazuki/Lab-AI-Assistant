import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { FetchReportClient } from "@/components/FetchReportClient";
import type { FetchReport } from "@/types";

const REPORT: FetchReport = {
  generated_at: "2026-12-06T12:00:00+00:00",
  fetcher_version: "acquisition/6",
  total: 100,
  ask: { full_text: 40, abstract_only: 45, nothing: 10, in_progress: 5 },
  statuses: [
    {
      status: "acquired",
      count: 40,
      with_abstract: 40,
      with_file: 40,
      no_identifier: 0,
      upload_only: 0,
      queued: 0,
      reasons: [{ outcome: "acquired", count: 40, by_current_fetcher: 40, hosts: [], notes: [] }],
    },
    {
      status: "partial",
      count: 40,
      with_abstract: 40,
      with_file: 0,
      no_identifier: 2,
      upload_only: 0,
      queued: 0,
      reasons: [
        {
          outcome: "robots_or_policy_blocked",
          count: 30,
          by_current_fetcher: 10,
          hosts: [{ host: "www.mdpi.com", count: 30 }],
          notes: [{ note: "www.mdpi.com's robots.txt does not allow <link>", count: 30 }],
        },
        { outcome: "none", count: 10, by_current_fetcher: 0, hosts: [], notes: [] },
      ],
    },
    {
      status: "assisted",
      count: 15,
      with_abstract: 5,
      with_file: 0,
      no_identifier: 0,
      upload_only: 15,
      queued: 0,
      reasons: [{ outcome: "not_found", count: 15, by_current_fetcher: 15, hosts: [], notes: [] }],
    },
    {
      status: "planned",
      count: 5,
      with_abstract: 0,
      with_file: 3,
      no_identifier: 0,
      upload_only: 0,
      queued: 2,
      reasons: [{ outcome: "none", count: 5, by_current_fetcher: 0, hosts: [], notes: [] }],
    },
  ],
  planned: { queued: 2, stale: 3, stale_with_file: 3, no_task: 2 },
  europe_pmc: { waiting: 50, with_pmcid: 3, with_doi_or_pmid: 55 },
  publishers: [{ prefix: "10.3390", count: 30, by_status: { partial: 30 } }],
  last_attempt_at: "2026-12-06T11:00:00+00:00",
};

vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/api")>();
  return {
    ...actual,
    fetchReport: vi.fn(async () => REPORT),
    fetchIncluded: vi.fn(async () => ({ task_id: "t1", state: "ready" })),
    fetchSweep: vi.fn(async () => ({
      task_id: "t1",
      state: "succeeded",
      settled: true,
      error: null,
      counts: {
        requeued: 53,
        replanned: 0,
        open_access_route_added: 50,
        stale_planned: 3,
        kept_for_a_person: 0,
        already_tried: 0,
        degraded_promoted: 0,
        still_degraded: 0,
      },
    })),
  };
});

const api = await import("@/lib/api");

describe("FetchReportClient", () => {
  beforeEach(() => window.localStorage.clear());

  it("says, per status, what it means for Ask, why papers are there and what to do", async () => {
    render(<FetchReportClient />);
    const partial = await screen.findByRole("region", { name: "Abstract only" });
    expect(within(partial).getByText("40 papers · 40%")).toBeInTheDocument();
    expect(within(partial).getByText(/Only its abstract is in Ask/)).toBeInTheDocument();
    expect(within(partial).getByText("The site forbids automated downloads")).toBeInTheDocument();
    expect(within(partial).getByText("www.mdpi.com")).toBeInTheDocument();
    expect(within(partial).getByText(/robots\.txt does not allow <link>/)).toBeInTheDocument();
    expect(within(partial).getByText(/20 were last asked by an earlier version/)).toBeInTheDocument();
    expect(within(partial).getByText(/2 have neither a DOI nor a PMID/)).toBeInTheDocument();

    const waiting = screen.getByRole("region", { name: "Waiting for an upload" });
    expect(within(waiting).getByText(/Upload these first: 10 have no abstract either/)).toBeInTheDocument();
    expect(within(waiting).getByText(/5 have an abstract Ask can use; 10 are not in Ask at all/)).toBeInTheDocument();

    const planned = screen.getByRole("region", { name: "Planned" });
    expect(within(planned).getByText(/3 finished fetching but still read "planned"/)).toBeInTheDocument();

    const publishers = screen.getByRole("table", { name: "Publishers of papers without a full text" });
    expect(within(publishers).getByText("MDPI")).toBeInTheDocument();
  });

  it("presses Fetch included papers and says what it queued", async () => {
    render(<FetchReportClient />);
    expect(await screen.findByText(/50 papers without a usable full text/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Fetch included papers" }));
    expect(api.fetchIncluded).toHaveBeenCalled();
    expect(
      await screen.findByText(/50 will be asked of Europe PMC by their DOI or PMID/),
    ).toBeInTheDocument();
    expect(screen.getByText(/3 still read "planned" after their fetch had finished/)).toBeInTheDocument();
  });

  it("downloads the papers behind a status, and behind each answer under it", async () => {
    render(<FetchReportClient />);
    const partial = await screen.findByRole("region", { name: "Abstract only" });

    const whole = within(partial).getByRole("group", {
      name: "Download the papers that are abstract only",
    });
    expect(within(whole).getByText("Download these 40 papers:")).toBeInTheDocument();
    expect(within(whole).getByRole("link", { name: "One CSV" })).toHaveAttribute(
      "href",
      "/assist/api/backend/acquisition-plans/export.csv?status=partial",
    );
    expect(
      within(whole).getByRole("link", { name: "A zip of CSVs, 100 papers each" }),
    ).toHaveAttribute("href", "/assist/api/backend/acquisition-plans/export.zip?status=partial");

    // A "why" row takes its own papers: the same status, narrowed to that answer.
    const blocked = within(partial).getByRole("group", {
      name: "Download the papers that are abstract only: The site forbids automated downloads",
    });
    expect(within(blocked).getByText("Download these 30:")).toBeInTheDocument();
    expect(within(blocked).getByRole("link", { name: "One CSV" })).toHaveAttribute(
      "href",
      "/assist/api/backend/acquisition-plans/export.csv?status=partial&outcome=robots_or_policy_blocked",
    );
    expect(
      within(blocked).getByRole("link", { name: "A zip of CSVs, 100 papers each" }),
    ).toHaveAttribute(
      "href",
      "/assist/api/backend/acquisition-plans/export.zip?status=partial&outcome=robots_or_policy_blocked",
    );

    // Including the answer that is no answer, which the queue filters as "none".
    expect(
      within(
        within(partial).getByRole("group", {
          name: "Download the papers that are abstract only: No source was asked",
        }),
      ).getByRole("link", { name: "One CSV" }),
    ).toHaveAttribute(
      "href",
      "/assist/api/backend/acquisition-plans/export.csv?status=partial&outcome=none",
    );

    // Fetched papers have no "why" list, and still download as a status.
    const fetched = screen.getByRole("region", { name: "Fetched" });
    expect(
      within(fetched).getByRole("group", { name: "Download the papers that are fetched" }),
    ).toBeInTheDocument();
  });

  it("downloads the papers behind the figures that cut across statuses", async () => {
    // What Ask can use, what a press of Fetch would move and a publisher's
    // papers are each counted over several statuses at once, so none of them is
    // a search of the queue. Each asks the report for itself by name instead.
    render(<FetchReportClient />);
    await screen.findByRole("region", { name: "Abstract only" });
    const csv = "/assist/api/backend/acquisition-plans/export.csv?group=";
    const zip = "/assist/api/backend/acquisition-plans/export.zip?group=";

    const ask = screen.getByRole("region", { name: "What Ask can use" });
    const nothing = within(ask).getByRole("group", {
      name: "Download the papers Ask has nothing of",
    });
    expect(within(nothing).getByText("Nothing (10):")).toBeInTheDocument();
    expect(within(nothing).getByRole("link", { name: "One CSV" })).toHaveAttribute(
      "href",
      `${csv}ask%3Anothing`,
    );
    expect(
      within(nothing).getByRole("link", { name: "A zip of CSVs, 100 papers each" }),
    ).toHaveAttribute("href", `${zip}ask%3Anothing`);
    const figures: [string, string, string][] = [
      ["Download the papers Ask can read in full", "ask%3Afull_text", "Full text (40):"],
      [
        "Download the papers Ask has only an abstract of",
        "ask%3Aabstract_only",
        "Abstract only (45):",
      ],
      ["Download the papers still being fetched", "ask%3Ain_progress", "Planned (5):"],
    ];
    for (const [name, group, label] of figures) {
      const figure = within(ask).getByRole("group", { name });
      expect(within(figure).getByText(label)).toBeInTheDocument();
      expect(within(figure).getByRole("link", { name: "One CSV" })).toHaveAttribute(
        "href",
        `${csv}${group}`,
      );
    }

    const press = screen.getByRole("region", {
      name: "Worth a press of Fetch included papers",
    });
    const stale = within(press).getByRole("group", {
      name: "Download the papers that finished fetching but still read planned",
    });
    expect(within(stale).getByText("Download these 3:")).toBeInTheDocument();
    expect(within(stale).getByRole("link", { name: "One CSV" })).toHaveAttribute(
      "href",
      `${csv}press%3Astale`,
    );
    expect(
      within(
        within(press).getByRole("group", {
          name: "Download the planned papers with no fetch task yet",
        }),
      ).getByRole("link", { name: "One CSV" }),
    ).toHaveAttribute("href", `${csv}press%3Ano_task`);
    expect(
      within(
        within(press).getByRole("group", {
          name: "Download the papers Europe PMC has not been asked about",
        }),
      ).getByRole("link", { name: "One CSV" }),
    ).toHaveAttribute("href", `${csv}press%3Aeurope_pmc`);

    // A publisher's row takes the papers counted under it, by its DOI prefix.
    const publishers = screen.getByRole("table", {
      name: "Publishers of papers without a full text",
    });
    const mdpi = within(publishers).getByRole("group", {
      name: "Download the papers from MDPI without a full text",
    });
    expect(within(mdpi).getByRole("link", { name: "One CSV" })).toHaveAttribute(
      "href",
      `${csv}publisher%3A10.3390`,
    );
    expect(
      within(mdpi).getByRole("link", { name: "A zip of CSVs, 100 papers each" }),
    ).toHaveAttribute("href", `${zip}publisher%3A10.3390`);
  });

  it("folds a status to its title bar and remembers it", async () => {
    render(<FetchReportClient />);
    const partial = await screen.findByRole("region", { name: "Abstract only" });
    const reasons = within(partial).getByRole("list", { name: "Why papers are abstract only" });
    expect(reasons).toBeVisible();
    await userEvent.click(within(partial).getByRole("button", { name: "Hide Abstract only" }));
    expect(reasons).not.toBeVisible();
    expect(window.localStorage.getItem("lab.panel.fetch-report.partial.collapsed")).toBe("1");
    await userEvent.click(within(partial).getByRole("button", { name: "Show Abstract only" }));
    expect(reasons).toBeVisible();
  });
});
