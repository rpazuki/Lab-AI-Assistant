import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { SearchClient, wordsToMark } from "@/components/SearchClient";
import type { SearchResult } from "@/types";

vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/api")>();
  return {
    ...actual,
    search: vi.fn(),
    openSearchPassage: vi.fn(),
    listCollections: vi.fn(async () => []),
  };
});

const api = await import("@/lib/api");

const RESULT: SearchResult = {
  handle: "E0123456789",
  passage: "chunk-1",
  score: 0.03,
  found_by: ["words", "meaning"],
  title: "Lipid accumulation in Yarrowia on glycerol",
  year: 2024,
  journal: "Metabolic Engineering",
  authors: ["Pazuki R", "Ledesma-Amaro R"],
  doi: "10.1/a",
  source_label: "doi:10.1/a",
  locator: "Results · p.4",
  section: "Results",
  page: 4,
  chunk_type: "paragraph",
  display_restricted: false,
  snippet: "Lipid accumulation reached 54% of dry cell weight on glycerol.",
  text: "Lipid accumulation reached 54% of dry cell weight on glycerol.",
  work_id: "w1",
};

describe("SearchClient", () => {
  beforeEach(() => vi.clearAllMocks());

  it("shows passages with their papers, how each was found, and the query's words marked", async () => {
    vi.mocked(api.search).mockResolvedValue({
      release_id: "r1",
      release_label: "rla-corpus 1.1.0",
      classification: "evidence",
      scope_id: null,
      withheld_by_policy: null,
      results_filtered: false,
      results: [RESULT, { ...RESULT, passage: "chunk-2", found_by: ["meaning"], handle: "E1111111111" }],
    });
    render(<SearchClient />);
    await userEvent.type(screen.getByRole("searchbox"), '"lipid accumulation" glycerol');
    await userEvent.selectOptions(screen.getByRole("combobox", { name: "Find by" }), "words");
    await userEvent.selectOptions(screen.getByRole("combobox", { name: "How many passages" }), "30");
    await userEvent.click(screen.getByRole("button", { name: "Search" }));

    expect(api.search).toHaveBeenCalledWith('"lipid accumulation" glycerol', 30, { match: "words" });
    expect(await screen.findByText("2 passages from 1 paper · release rla-corpus 1.1.0")).toBeInTheDocument();
    const results = screen.getByRole("list", { name: "Search results" });
    expect(within(results).getAllByText("by meaning")).toHaveLength(2);
    expect(within(results).getAllByText("by words")).toHaveLength(1);
    expect(within(results).getAllByText("Results · page 4")).toHaveLength(2);
    // The query's words are marked in the passage.
    const marks = Array.from(results.querySelectorAll("mark")).map((mark) => mark.textContent);
    expect(marks).toEqual(expect.arrayContaining(["Lipid", "accumulation", "glycerol"]));
    // No answer and no "not cited" note: there is no answer here.
    expect(screen.queryByText(/Not cited/)).not.toBeInTheDocument();
  });

  it("opens a passage in its paper", async () => {
    vi.mocked(api.search).mockResolvedValue({
      release_id: "r1",
      release_label: "rla-corpus 1.1.0",
      classification: "evidence",
      scope_id: null,
      withheld_by_policy: null,
      results_filtered: true,
      results: [RESULT],
    });
    vi.mocked(api.openSearchPassage).mockResolvedValue({
      resolved: true,
      span: null,
      nodes: [
        {
          node_id: "p-3",
          kind: "paragraph",
          row: null,
          column: null,
          text: "Before. Lipid accumulation reached 54% of dry cell weight on glycerol. After.",
        },
      ],
      place: { section_path: ["Results"], paragraph: 2, paragraphs: 5, page: 4, paragraph_on_page: 1, paragraphs_on_page: 3 },
      release_label: "rla-corpus 1.1.0",
    });
    render(<SearchClient />);
    await userEvent.type(screen.getByRole("searchbox"), "glycerol");
    await userEvent.click(screen.getByRole("button", { name: "Search" }));
    expect(await screen.findByText(/your access does not include their papers/)).toBeInTheDocument();

    await userEvent.click(await screen.findByRole("button", { name: "Open in its paper" }));
    await waitFor(() => expect(api.openSearchPassage).toHaveBeenCalledWith("chunk-1", "r1"));
    expect(await screen.findByText("The 2nd of 5 paragraphs of Results.")).toBeInTheDocument();
    expect(screen.getByText("Page 4: the 1st of 3 paragraphs on the page, near the top.")).toBeInTheDocument();
  });

  it("says when nothing matches", async () => {
    vi.mocked(api.search).mockResolvedValue({
      release_id: "r1",
      release_label: null,
      classification: "evidence",
      scope_id: null,
      withheld_by_policy: null,
      results_filtered: false,
      results: [],
    });
    render(<SearchClient />);
    await userEvent.type(screen.getByRole("searchbox"), "unobtainium");
    await userEvent.click(screen.getByRole("button", { name: "Search" }));
    expect(await screen.findByText(/No passage matches/)).toBeInTheDocument();
  });

  it("searches one collection, and says which it searched", async () => {
    vi.mocked(api.listCollections).mockResolvedValue([
      { scope_id: "s2", name: "Oleaginous yeasts" },
      { scope_id: "s1", name: "Yarrowia lipolytica" },
    ]);
    vi.mocked(api.search).mockResolvedValue({
      release_id: "r1",
      release_label: "rla-corpus 1.1.0",
      classification: "evidence",
      scope_id: "s1",
      withheld_by_policy: null,
      results_filtered: false,
      results: [RESULT],
    });
    render(<SearchClient />);
    const menu = await screen.findByRole("combobox", { name: "Collection" });
    await userEvent.selectOptions(menu, "s1");
    await userEvent.type(screen.getByRole("searchbox"), "glycerol");
    await userEvent.click(screen.getByRole("button", { name: "Search" }));

    expect(api.search).toHaveBeenCalledWith("glycerol", 20, { match: "both", scopeId: "s1" });
    expect(
      await screen.findByText(/1 passage from 1 paper · in Yarrowia lipolytica/),
    ).toBeInTheDocument();
  });

  it("searches everything readable by default, which is wider than any collection", async () => {
    // Not the same as picking every entry: a paper no collection found belongs
    // under none of them and is searched all the same.
    vi.mocked(api.listCollections).mockResolvedValue([{ scope_id: "s1", name: "Yarrowia" }]);
    vi.mocked(api.search).mockResolvedValue({
      release_id: "r1",
      release_label: null,
      classification: "evidence",
      scope_id: null,
      withheld_by_policy: null,
      results_filtered: false,
      results: [],
    });
    render(<SearchClient />);
    const menu = await screen.findByRole("combobox", { name: "Collection" });
    expect(within(menu).getByRole("option", { name: "Everything you can read" })).toBeInTheDocument();
    await userEvent.type(screen.getByRole("searchbox"), "glycerol");
    await userEvent.click(screen.getByRole("button", { name: "Search" }));

    expect(api.search).toHaveBeenCalledWith("glycerol", 20, { match: "both", scopeId: undefined });
  });

  it("offers no collection menu where this member may reach none", async () => {
    vi.mocked(api.listCollections).mockResolvedValue([]);
    render(<SearchClient />);
    await waitFor(() => expect(api.listCollections).toHaveBeenCalled());

    expect(screen.queryByRole("combobox", { name: "Collection" })).toBeNull();
  });
});

describe("wordsToMark", () => {
  it("keeps phrase words, drops or, -words and short words", () => {
    expect(wordsToMark('"lipid accumulation" oleic or linoleic -glucose of')).toEqual([
      "lipid",
      "accumulation",
      "oleic",
      "linoleic",
    ]);
  });
});
