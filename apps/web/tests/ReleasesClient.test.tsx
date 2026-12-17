import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { ReleasesClient } from "@/components/ReleasesClient";

vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/api")>();
  return {
    ...actual,
    listReleases: vi.fn(),
    publishRelease: vi.fn(),
    buildExport: vi.fn(),
    draftRelease: vi.fn(),
    releaseChanges: vi.fn(),
    reindexRelease: vi.fn(),
  };
});

const api = await import("@/lib/api");

const APPROVED = {
  id: "rel-3",
  name: "corpus",
  semantic_version: "1.2.0",
  status: "approved",
  manifest_sha256: "abcdef0123456789",
  gate_results: { claims_reviewed: true },
  projection_ready_profiles: ["hashing-v1"],
  collections: [],
  collections_filtered: false,
  collections_recorded: false,
};

const YEASTS = { scope_version_id: "ver-1", name: "Yarrowia lipolytica" };
const LIPIDS = { scope_version_id: "ver-2", name: "Lipid metabolism" };

describe("ReleasesClient", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(api.listReleases).mockResolvedValue({ items: [APPROVED], aliases: [], next_cursor: null, total: 1 } as never);
  });

  it("offers to delete an approved release only while it was never published", async () => {
    vi.mocked(api.listReleases).mockResolvedValue({
      items: [
        { ...APPROVED, published_at: null },
        { ...APPROVED, id: "rel-4", semantic_version: "1.3.0", status: "published", published_at: "2026-11-20T10:00:00Z" },
        { ...APPROVED, id: "rel-5", semantic_version: "1.4.0", status: "validated", published_at: null },
      ],
      aliases: [],
      next_cursor: null,
      total: 3,
    } as never);
    render(<ReleasesClient />);
    expect(await screen.findByRole("button", { name: /Delete release corpus@1\.2\.0/ })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Delete release corpus@1\.4\.0/ })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Delete release corpus@1\.3\.0/ })).toBeNull();
  });

  it("publishes without asking about evaluation", async () => {
    vi.mocked(api.publishRelease).mockResolvedValueOnce({
      alias: "current",
      release_id: "rel-3",
      previous_release_id: null,
    });
    render(<ReleasesClient />);
    await userEvent.click(await screen.findByRole("button", { name: "Publish" }));
    expect(api.publishRelease).toHaveBeenCalledWith("rel-3", "current");
    expect(await screen.findByText("corpus@1.2.0 is now current.")).toBeInTheDocument();
    expect(screen.queryByText(/required benchmark/)).not.toBeInTheDocument();
  });

  it("builds an export and links each file for download", async () => {
    vi.mocked(api.buildExport).mockResolvedValue({
      valid: true,
      problems: [],
      row_counts: {},
      files: ["README.md", "data/long-form.csv", "data/wide-form.xlsx"],
    });
    render(<ReleasesClient />);
    await userEvent.click(await screen.findByRole("button", { name: "Build export" }));
    const all = await screen.findByRole("link", { name: "Download everything (.zip)" });
    expect(all).toHaveAttribute("href", expect.stringMatching(/\/api\/backend\/exports\/rel-3\/download$/));
    expect(screen.getByRole("link", { name: "wide-form.xlsx" })).toHaveAttribute(
      "href",
      expect.stringMatching(/download\?file=data%2Fwide-form\.xlsx$/),
    );
    expect(screen.getByText("Also in the zip: README.md")).toBeInTheDocument();
  });

  it("drafts after the current release and says what changed since it", async () => {
    const PUBLISHED = { ...APPROVED, id: "rel-2", semantic_version: "1.1.0", status: "published", published_at: "2026-11-01T10:00:00Z" };
    vi.mocked(api.listReleases).mockResolvedValue({
      items: [PUBLISHED],
      aliases: [{ alias: "current", release_id: "rel-2", previous_release_id: null }],
      next_cursor: null,
      total: 1,
    } as never);
    vi.mocked(api.draftRelease).mockResolvedValue({
      release_id: "rel-9",
      status: "draft",
      manifest_sha256: "f",
      items: 1230,
      diff: { added: 12, changed: 3, removed: 1, unchanged: 1215, full_build: false },
    });
    render(<ReleasesClient />);
    await userEvent.click(await screen.findByRole("button", { name: "Draft from approved material" }));
    expect(api.draftRelease).toHaveBeenCalledWith(expect.objectContaining({ parent_release_id: "rel-2" }));
    expect(
      await screen.findByText(/with 1,230 papers\. Since corpus@1\.1\.0: 12 added, 3 changed, 1 removed, 1,215 unchanged\./),
    ).toBeInTheDocument();
  });

  it("drafts a first release with nothing to follow", async () => {
    vi.mocked(api.draftRelease).mockResolvedValue({
      release_id: "rel-9",
      status: "draft",
      manifest_sha256: "f",
      items: 1,
      diff: { added: 1, changed: 0, removed: 0, unchanged: 0, full_build: true },
    });
    render(<ReleasesClient />);
    await userEvent.click(await screen.findByRole("button", { name: "Draft from approved material" }));
    expect(vi.mocked(api.draftRelease).mock.calls[0]?.[0]).not.toHaveProperty("parent_release_id");
    expect(await screen.findByText(/with 1 paper\. Nothing is published yet/)).toBeInTheDocument();
  });

  it("shows what a release adds and drops, and why, when opened", async () => {
    vi.mocked(api.listReleases).mockResolvedValue({
      items: [
        { ...APPROVED, id: "rel-9", semantic_version: "1.3.0", status: "draft", parent_release_id: "rel-3" },
        { ...APPROVED, parent_release_id: null },
      ],
      aliases: [],
      next_cursor: null,
      total: 2,
    } as never);
    vi.mocked(api.releaseChanges).mockResolvedValue({
      release_id: "rel-9",
      parent: { id: "rel-3", name: "corpus", semantic_version: "1.2.0" },
      items: 11,
      added: 3,
      changed: 0,
      removed: 1,
      unchanged: 8,
      papers: {
        added: [{ work_id: "w-1", title: "Lipid bodies in Yarrowia", year: 2024, dois: ["10.1/x"] }],
        changed: [],
        removed: [{ work_id: "w-2", title: "A duplicate", year: 2023, dois: [], why: "merged" }],
      },
    });
    render(<ReleasesClient />);
    // Only the release that follows another offers the comparison.
    const summaries = await screen.findAllByText(/^What changed since/);
    expect(summaries).toHaveLength(1);
    expect(api.releaseChanges).not.toHaveBeenCalled();
    await userEvent.click(screen.getByText("What changed since corpus@1.2.0"));
    expect(await screen.findByText(/11 papers: 3 added, 0 changed, 1 removed, 8 unchanged\./)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "10.1/x" })).toHaveAttribute("href", "https://doi.org/10.1/x");
    expect(screen.getByText(/merged into another paper/)).toBeInTheDocument();
    expect(screen.getByText(/and 2 more not listed here/)).toBeInTheDocument();
    expect(screen.queryByText(/^Changed/)).toBeNull();
  });

  it("offers a rebuild only when an index failed its chunk-count check", async () => {
    vi.mocked(api.listReleases).mockResolvedValue({
      items: [
        { ...APPROVED, gate_results: { claims_reviewed: true, projection_membership: false } },
        { ...APPROVED, id: "rel-4", semantic_version: "1.3.0" },
      ],
      aliases: [],
      next_cursor: null,
      total: 2,
    } as never);
    vi.mocked(api.reindexRelease).mockResolvedValue({
      release_id: "rel-3",
      status: "approved",
      indexing_tasks: ["task-1"],
    });
    render(<ReleasesClient />);
    const rebuild = await screen.findAllByRole("button", { name: "Rebuild index" });
    expect(rebuild).toHaveLength(1);
    expect(screen.getAllByRole("button", { name: "Publish" })[0]).toBeDisabled();
    await userEvent.click(rebuild[0]!);
    expect(api.reindexRelease).toHaveBeenCalledWith("rel-3");
    expect(
      await screen.findByText(/Rebuilding the index of corpus@1\.2\.0\. Publish is offered once it passes its check\./),
    ).toBeInTheDocument();
  });

  it("names the collections a release was drawn from", async () => {
    vi.mocked(api.listReleases).mockResolvedValue({
      items: [{ ...APPROVED, collections: [YEASTS, LIPIDS], collections_recorded: true }],
      aliases: [],
      next_cursor: null,
      total: 1,
    } as never);
    render(<ReleasesClient />);
    // Without this the row is "corpus@1.2.0" and nothing else: every release is
    // called corpus, so the version is all that tells them apart.
    expect(
      await screen.findByText("From Yarrowia lipolytica, Lipid metabolism"),
    ).toBeInTheDocument();
  });

  it("says a release drew from collections this reader may not read", async () => {
    vi.mocked(api.listReleases).mockResolvedValue({
      items: [
        { ...APPROVED, collections: [YEASTS], collections_filtered: true, collections_recorded: true },
      ],
      aliases: [],
      next_cursor: null,
      total: 1,
    } as never);
    render(<ReleasesClient />);
    // A short list that read as the whole list would misdescribe the release.
    expect(
      await screen.findByText("From Yarrowia lipolytica, and more you can\u2019t read"),
    ).toBeInTheDocument();
  });

  it("says nothing was recorded rather than claiming no collection found it", async () => {
    render(<ReleasesClient />);
    // A release drafted before releases recorded this says neither; the row
    // must not put the stronger claim in its mouth.
    expect(await screen.findByText("No collection recorded")).toBeInTheDocument();
  });

  it("names the release an alias serves, and the collections behind it", async () => {
    vi.mocked(api.listReleases).mockResolvedValue({
      items: [APPROVED],
      aliases: [
        {
          alias: "current",
          release_id: "rel-1",
          previous_release_id: "rel-0",
          release: {
            id: "rel-1",
            name: "corpus",
            semantic_version: "1.1.0",
            collections: [YEASTS],
            collections_filtered: false,
            collections_recorded: true,
          },
          previous_release: {
            id: "rel-0",
            name: "corpus",
            semantic_version: "1.0.0",
            collections: [],
            collections_filtered: false,
            collections_recorded: true,
          },
        },
      ],
      next_cursor: null,
      total: 1,
    } as never);
    render(<ReleasesClient />);
    // It used to print the uuid the alias points at, which names nothing — and
    // this is the release Ask is answering from, so it is the one worth naming.
    expect(await screen.findByText("corpus@1.1.0")).toBeInTheDocument();
    expect(screen.getByText("\u00b7 From Yarrowia lipolytica")).toBeInTheDocument();
    expect(screen.getByText("(previously corpus@1.0.0)")).toBeInTheDocument();
    expect(screen.queryByText(/rel-1/)).toBeNull();
  });

  it("works out the collections of a release that recorded none, and says it did", async () => {
    vi.mocked(api.listReleases).mockResolvedValue({
      items: [{ ...APPROVED, collections: [YEASTS], collections_recorded: false }],
      aliases: [],
      next_cursor: null,
      total: 1,
    } as never);
    render(<ReleasesClient />);
    // A release drafted before releases recorded their collections is published
    // and immutable, so it will never carry them. Its papers still say which
    // collections hold them — a weaker claim than the record, and marked as one.
    expect(
      await screen.findByText("From Yarrowia lipolytica \u2014 worked out from its papers"),
    ).toBeInTheDocument();
  });

  it("says an alias points at nothing rather than leaving the line blank", async () => {
    vi.mocked(api.listReleases).mockResolvedValue({
      items: [APPROVED],
      aliases: [
        { alias: "current", release_id: null, previous_release_id: null, release: null, previous_release: null },
      ],
      next_cursor: null,
      total: 1,
    } as never);
    render(<ReleasesClient />);
    expect(await screen.findByText("unset")).toBeInTheDocument();
  });
});
