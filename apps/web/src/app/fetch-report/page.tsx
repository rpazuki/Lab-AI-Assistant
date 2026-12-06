import { FetchReportClient } from "@/components/FetchReportClient";
import { PageHeader } from "@/components/ui/primitives";

export default function FetchReportPage() {
  return (
    <>
      <PageHeader
        help="/help/fetch-report"
        pretitle="Curation"
        title="Fetch report"
        description="Where every included paper's full text stands, why, and what can be done about it."
      />
      <FetchReportClient />
    </>
  );
}
