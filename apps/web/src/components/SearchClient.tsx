"use client";

/**
 * Search: Ask without the model.
 *
 * The same retrieval Ask runs, the same release and access rules, stopped before
 * an answer is written: the passages themselves are the result, each with its
 * paper and where in the paper it is. Nothing is sent to a model, nothing is
 * stored, and no token allowance is used.
 *
 * It is more than a phrase search. A passage is found by its **words** (every
 * word of the query, or a "quoted phrase" exactly) or by its **meaning** (close
 * to the query even in other words), and each result says which. Words of the
 * query are marked in the passage, and a passage opens in its paper: the whole
 * paragraph and its section, paragraph and page.
 */

import { useState } from "react";

import { type ContextState, SourceCard } from "@/components/ask/SourceCard";
import { CollectionFilter, useCollections } from "@/components/CollectionFilter";
import { InfoTip } from "@/components/ui/InfoTip";
import { Alert, Button, Empty, Input, Panel, StateChip, rowList } from "@/components/ui/primitives";
import { openSearchPassage, search } from "@/lib/api";
import type { SearchMatch, SearchResponse, SearchResult } from "@/types";

const SIZES = [10, 20, 30, 50] as const;

const selectClass =
  "rounded-control border border-border-strong bg-surface px-2 py-2 text-sm text-ink shadow-control";

/** The query's words worth marking in a passage: phrases' words, not or, not -words. */
export function wordsToMark(query: string): string[] {
  const words = query
    .replace(/"/g, " ")
    .split(/\s+/)
    .filter((word) => word && !word.startsWith("-") && word.toLowerCase() !== "or")
    .map((word) => word.replace(/[^\p{L}\p{N}-]/gu, ""))
    .filter((word) => word.length > 2);
  return Array.from(new Set(words));
}

function FoundBy({ result }: { result: SearchResult }) {
  return (
    <span className="flex items-center gap-1">
      {result.found_by.map((how) => (
        <StateChip key={how} state={`by ${how}`} kind="found_by" />
      ))}
    </span>
  );
}

export function SearchClient() {
  const [query, setQuery] = useState("");
  const [match, setMatch] = useState<SearchMatch>("both");
  const collections = useCollections();
  /** The collection searched, or "" for everything this member may read. */
  const [scopeId, setScopeId] = useState("");
  const [size, setSize] = useState<number>(20);
  const [answer, setAnswer] = useState<SearchResponse | null>(null);
  const [searched, setSearched] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [opened, setOpened] = useState<Record<string, ContextState>>({});

  async function run(event?: React.FormEvent) {
    event?.preventDefault();
    const text = query.trim();
    if (!text) return;
    setBusy(true);
    setError(null);
    try {
      setAnswer(await search(text, size, { match, scopeId: scopeId || undefined }));
      setSearched(text);
      setOpened({});
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : "the search failed");
    } finally {
      setBusy(false);
    }
  }

  async function open(result: SearchResult) {
    setOpened((current) => ({ ...current, [result.passage]: { state: "loading" } }));
    try {
      const context = await openSearchPassage(result.passage, answer?.release_id);
      setOpened((current) => ({ ...current, [result.passage]: { state: "open", context } }));
    } catch (caught) {
      setOpened((current) => ({
        ...current,
        [result.passage]: {
          state: "failed",
          reason: caught instanceof Error ? caught.message : "the passage could not be opened",
        },
      }));
    }
  }

  const results = answer?.results ?? [];
  const papers = new Set(results.map((result) => result.work_id ?? result.title));
  const marked = wordsToMark(searched);

  return (
    <div className="space-y-4">
      <form
        onSubmit={run}
        className="space-y-3 rounded-card border border-border bg-surface p-4 shadow-card"
      >
        <div className="flex flex-wrap items-end gap-2">
          <label className="min-w-64 flex-1 space-y-1.5 text-sm">
            <span className="flex items-center gap-1 font-medium text-ink">
              Search the published corpus
            </span>
            <Input
              type="search"
              aria-label="Search the published corpus"
              placeholder='e.g. "lipid accumulation" yarrowia -glucose'
              value={query}
              onChange={(event) => setQuery(event.target.value)}
            />
          </label>
          <InfoTip label="How to write a search">
            Words: passages holding every word. &quot;A quoted phrase&quot;: those exact words in
            that order. or: either side, as in oleic or linoleic. -word: leave out passages with
            that word. Passages close in meaning are found too, unless you keep to words.
          </InfoTip>
          <CollectionFilter collections={collections} value={scopeId} onChange={setScopeId} />
          <label className="space-y-1.5 text-sm">
            <span className="flex items-center gap-1 font-medium text-ink">Find by</span>
            <select
              aria-label="Find by"
              className={selectClass}
              value={match}
              onChange={(event) => setMatch(event.target.value as SearchMatch)}
            >
              <option value="both">words and meaning</option>
              <option value="words">words only</option>
              <option value="meaning">meaning only</option>
            </select>
          </label>
          <label className="space-y-1.5 text-sm">
            <span className="block font-medium text-ink">Passages</span>
            <select
              aria-label="How many passages"
              className={selectClass}
              value={size}
              onChange={(event) => setSize(Number(event.target.value))}
            >
              {SIZES.map((count) => (
                <option key={count} value={count}>
                  {count}
                </option>
              ))}
            </select>
          </label>
          <Button type="submit" disabled={busy || !query.trim()}>
            {busy ? "Searching…" : "Search"}
          </Button>
        </div>
        <p className="text-xs text-muted">
          No model is involved: the passages themselves are the result. Nothing leaves this
          installation, nothing is saved, and no token allowance is used.
        </p>
      </form>

      {error ? (
        <Alert tone="danger" role="alert">
          {error}
        </Alert>
      ) : null}

      {answer === null ? (
        <Panel title="Results">
          <Empty>
            Search for what the papers say: a strain, a product, a method, a condition. Each
            passage comes with its paper, where in the paper it is, and how it was found; open
            it to read the whole paragraph.
          </Empty>
        </Panel>
      ) : (
        <Panel
          title="Results"
          flush
          aside={
            <span role="status" className="text-xs text-muted">
              {results.length} passage{results.length === 1 ? "" : "s"} from {papers.size} paper
              {papers.size === 1 ? "" : "s"}
              {answer.scope_id
                ? ` · in ${
                    collections.find((one) => one.scope_id === answer.scope_id)?.name ??
                    "one collection"
                  }`
                : ""}
              {answer.release_label ? ` · release ${answer.release_label}` : ""}
            </span>
          }
        >
          {answer.results_filtered ? (
            <div className="px-5 pt-3">
              <Alert tone="info" role="status">
                Some passages are not shown because your access does not include their papers.
                {answer.withheld_by_policy !== null
                  ? ` ${answer.withheld_by_policy} were left out.`
                  : " Ask an admin if you need them."}
              </Alert>
            </div>
          ) : null}
          {results.length === 0 ? (
            <div className="px-5 py-3">
              <Empty>
                No passage matches. Try fewer words, drop a quoted phrase, or find by meaning.
              </Empty>
            </div>
          ) : (
            <ol className={rowList} aria-label="Search results">
              {results.map((result, index) => (
                <SourceCard
                  key={result.passage}
                  context="search"
                  source={result}
                  number={index + 1}
                  highlight={marked}
                  badges={<FoundBy result={result} />}
                  opened={opened[result.passage]}
                  onOpen={() => void open(result)}
                  onClose={() =>
                    setOpened((current) => {
                      const next = { ...current };
                      delete next[result.passage];
                      return next;
                    })
                  }
                />
              ))}
            </ol>
          )}
        </Panel>
      )}
    </div>
  );
}
