"use client";

/**
 * Which collection to ask or search within: one menu, shared by Ask and Search,
 * so the two never offer different words for the same choice.
 *
 * It offers only collections this member may reach, because the server offers
 * only those (`GET /collections`). A menu built from the curation record would
 * name collections whose papers the asker is then refused, which reads as the
 * app being broken rather than as access working as it should.
 *
 * Choosing nothing is the default, and it is **wider** than picking every entry:
 * a paper no collection found — uploaded by hand, or left behind when a
 * discovery run was deleted — belongs under none of them and is still read.
 *
 * The menu is not drawn where there is no collection at all: a choice with
 * nothing to choose between is furniture.
 */

import { useEffect, useState } from "react";

import { listCollections } from "@/lib/api";
import type { Collection } from "@/types";

const selectClass =
  "rounded-control border border-border-strong bg-surface px-2 py-2 text-sm text-ink shadow-control";

/**
 * The collections this member may ask about.
 *
 * A failure is an empty list rather than an error on screen: the filter is a
 * narrowing, so losing it costs the reader nothing they had — every collection
 * they may reach is still searched, which is what not choosing one means.
 */
export function useCollections(): Collection[] {
  const [collections, setCollections] = useState<Collection[]>([]);
  useEffect(() => {
    listCollections()
      .then(setCollections)
      .catch(() => setCollections([]));
  }, []);
  return collections;
}

export function CollectionFilter({
  collections,
  value,
  onChange,
}: {
  collections: Collection[];
  /** The chosen `scope_id`, or "" for everything this member may read. */
  value: string;
  onChange: (scopeId: string) => void;
}) {
  if (collections.length === 0) return null;
  // `block`, not the default inline. An inline label does not contain a `select`
  // this tall: the select hangs about ten pixels below the label's own box, and
  // a stack above measures its gap from the label, so what is left under the
  // select is most of the gap short of what was asked for — it reads as the menu
  // resting on whatever is below. A flex row (Search) blockifies its items
  // anyway, which is why only the stack on Ask showed it.
  return (
    <label className="block space-y-1.5 text-sm">
      <span className="block font-medium text-ink">Collection</span>
      <select
        className={selectClass}
        value={value}
        onChange={(event) => onChange(event.target.value)}
      >
        <option value="">Everything you can read</option>
        {collections.map((collection) => (
          <option key={collection.scope_id} value={collection.scope_id}>
            {collection.name}
          </option>
        ))}
      </select>
    </label>
  );
}
