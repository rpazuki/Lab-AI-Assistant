"use client";

/**
 * Choose the papers that answer a benchmark question, by finding them.
 *
 * Type words from a title, or paste a DOI, PMID or PMCID: matching papers are
 * listed with their authors, journal and year, and **Add** puts one in the case.
 * A case names a paper by its strongest identifier (``doi:…`` first), which is
 * what the benchmark file stores; nobody has to know an internal id. A paper this
 * installation does not hold can still be added by its identifier, marked as
 * one a run will count as a miss, since a gold paper the corpus lacks is a recall
 * failure, not a question to leave out.
 */

import { useEffect, useRef, useState } from "react";

import { Button, Input } from "@/components/ui/primitives";
import { findEvaluationPapers } from "@/lib/api";
import type { EvaluationPaper } from "@/types";

/** How long typing pauses before a search goes out. */
const SEARCH_DELAY_MS = 300;

function authorsLine(paper: EvaluationPaper): string {
  const names = paper.authors ?? [];
  if (names.length === 0) return "";
  return paper.more_authors ? `${names.join(", ")} et al.` : names.join(", ");
}

function PaperLine({ paper }: { paper: EvaluationPaper }) {
  if (!paper.found) {
    return (
      <span className="min-w-0">
        <span className="font-mono text-xs text-ink">{paper.ref}</span>{" "}
        <span className="text-xs text-warning-strong">
          — not in this collection: a run counts it as a miss
        </span>
      </span>
    );
  }
  const meta = [authorsLine(paper), paper.journal, paper.year].filter(Boolean).join(" · ");
  return (
    <span className="min-w-0">
      <span className="block text-sm font-medium text-heading">{paper.title ?? "Untitled"}</span>
      {meta ? <span className="block text-xs text-muted">{meta}</span> : null}
      <span className="block font-mono text-xs text-muted">{paper.ref}</span>
    </span>
  );
}

export function PaperPicker({
  value,
  onChange,
  label,
}: {
  /** The case's relevant entries, as the benchmark stores them. */
  value: string[];
  onChange: (next: string[]) => void;
  /** Names the picker for screen readers: "Relevant papers for q1". */
  label: string;
}) {
  const [query, setQuery] = useState("");
  const [results, setResults] = useState<EvaluationPaper[] | null>(null);
  const [searching, setSearching] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  // What each chosen entry is, so the case shows papers rather than identifiers.
  const [described, setDescribed] = useState<Record<string, EvaluationPaper>>({});
  const latest = useRef(0);

  // Describe entries the case had before this editor opened (a file, a version).
  useEffect(() => {
    const unknown = value.filter((ref) => !(ref in described));
    if (unknown.length === 0) return;
    let cancelled = false;
    findEvaluationPapers({ refs: unknown })
      .then(({ items }) => {
        if (cancelled) return;
        setDescribed((current) => {
          const next = { ...current };
          items.forEach((item, index) => {
            next[unknown[index]!] = { ...item, ref: unknown[index]! };
          });
          return next;
        });
      })
      .catch(() => undefined);
    return () => {
      cancelled = true;
    };
  }, [value, described]);

  useEffect(() => {
    const text = query.trim();
    if (text.length < 2) {
      setResults(null);
      return;
    }
    const ticket = ++latest.current;
    const timer = window.setTimeout(() => {
      setSearching(true);
      findEvaluationPapers({ q: text, limit: 10 })
        .then(({ items }) => {
          if (ticket === latest.current) {
            setResults(items);
            setProblem(null);
          }
        })
        .catch((caught: unknown) => {
          if (ticket === latest.current) {
            setProblem(caught instanceof Error ? caught.message : "the search failed");
          }
        })
        .finally(() => {
          if (ticket === latest.current) setSearching(false);
        });
    }, SEARCH_DELAY_MS);
    return () => window.clearTimeout(timer);
  }, [query]);

  function add(paper: EvaluationPaper) {
    const ref = paper.ref ?? paper.work_id;
    if (!ref || value.includes(ref)) return;
    setDescribed((current) => ({ ...current, [ref]: { ...paper, ref } }));
    onChange([...value, ref]);
  }

  return (
    <div className="space-y-2" role="group" aria-label={label}>
      {value.length > 0 ? (
        <ul className="space-y-1.5">
          {value.map((ref) => (
            <li
              key={ref}
              className="flex items-start gap-2 rounded-control border border-border bg-surface px-3 py-2"
            >
              <PaperLine paper={described[ref] ?? { ref, work_id: null, found: true, title: ref }} />
              <Button
                variant="ghost"
                size="sm"
                className="ml-auto shrink-0"
                aria-label={`Remove ${described[ref]?.title ?? ref}`}
                onClick={() => onChange(value.filter((other) => other !== ref))}
              >
                Remove
              </Button>
            </li>
          ))}
        </ul>
      ) : (
        <p className="text-xs text-muted">No relevant paper yet: find one below.</p>
      )}
      <Input
        type="search"
        aria-label={`Find a paper for ${label.replace(/^Relevant papers for /, "")}`}
        placeholder="Find a paper: words from its title, or a DOI, PMID or PMCID"
        value={query}
        onChange={(event) => setQuery(event.target.value)}
      />
      {searching ? <p className="text-xs text-muted">Searching…</p> : null}
      {problem ? <p className="text-xs text-danger-strong">{problem}</p> : null}
      {results !== null && !searching ? (
        results.length === 0 ? (
          <p className="text-xs text-muted">
            No included paper has all of these words in its title. Try fewer words, or its DOI.
          </p>
        ) : (
          <ul className="max-h-72 space-y-1 overflow-y-auto rounded-control border border-border bg-surface p-1">
            {results.map((paper, index) => {
              const ref = paper.ref ?? paper.work_id ?? "";
              const chosen = value.includes(ref);
              return (
                <li
                  key={`${ref}-${index}`}
                  className="flex items-start gap-2 rounded-control px-2 py-1.5 hover:bg-surface-subtle"
                >
                  <PaperLine paper={paper} />
                  <Button
                    variant={chosen ? "ghost" : "primary"}
                    size="sm"
                    className="ml-auto shrink-0"
                    disabled={chosen || !ref}
                    aria-label={`Add ${paper.title ?? ref}`}
                    onClick={() => add(paper)}
                  >
                    {chosen ? "Added" : "Add"}
                  </Button>
                </li>
              );
            })}
          </ul>
        )
      ) : null}
    </div>
  );
}
