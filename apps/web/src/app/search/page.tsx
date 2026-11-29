import { SearchClient } from "@/components/SearchClient";
import { PageHeader } from "@/components/ui/primitives";

export default function SearchPage() {
  return (
    <>
      <PageHeader
        help="/help/search"
        pretitle="Published corpus"
        title="Search"
        description="Find passages in the published papers by their words or their meaning, with no model writing an answer."
      />
      <SearchClient />
    </>
  );
}
