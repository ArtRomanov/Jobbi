import { Badge } from "@/shared/ui";
import { getPageCountLabel } from "../lib/card-labels";
import { MAX_CV_PAGES } from "../lib/constants";
import { useCvPageCount } from "../model/cv-page-counter";

/**
 * How many A4 pages the new CV of a whole-CV card takes in "Export PDF",
 * warning-coloured over `MAX_CV_PAGES`. Shows nothing while counting, on an
 * error, or when the page gave no counter.
 */
export function CvPageCountBadge({ content }: { content: string }) {
  const count = useCvPageCount(content);
  if (count.status !== "done" || count.pages < 1) return null;
  const over = count.pages > MAX_CV_PAGES;
  return (
    <p style={{ margin: 0 }}>
      <Badge tone={over ? "warning" : "success"}>{getPageCountLabel(count.pages)}</Badge>
    </p>
  );
}
