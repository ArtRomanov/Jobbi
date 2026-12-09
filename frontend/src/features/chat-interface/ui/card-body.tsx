import { useMemo } from "react";
import type { ChangeCard } from "@/entities/chat";
import { buildCardDiff, markAllLines } from "../lib/build-diff-rows";
import { getInsertLabel } from "../lib/card-labels";
import { DiffLinesView } from "./diff-lines-view";
import { WholeCvDiff } from "./whole-cv-diff";

interface CardBodyProps {
  card: ChangeCard;
  /** Pending and on the newest message: only then is the PDF page count worth its render. */
  isDecidable?: boolean;
}

/**
 * The passage of a card: Before/After for replace, a per-section diff for the
 * whole CV (replace_all), the added or removed lines otherwise.
 */
export function CardBody({ card, isDecidable = false }: CardBodyProps) {
  const { op, before_text: beforeText, after_text: afterText } = card;
  const diff = useMemo(
    () => (op === "replace" ? buildCardDiff(beforeText, afterText) : null),
    [op, beforeText, afterText],
  );

  if (op === "replace_all") {
    return (
      <WholeCvDiff
        beforeText={beforeText}
        afterText={afterText}
        showPageCount={isDecidable}
      />
    );
  }
  if (diff) {
    return (
      <>
        <DiffLinesView label="Before" rows={diff.before} />
        <DiffLinesView label="After" rows={diff.after} />
      </>
    );
  }
  if (op === "insert") {
    return (
      <DiffLinesView
        label={getInsertLabel(card)}
        rows={markAllLines(afterText, "added")}
      />
    );
  }
  return (
    <DiffLinesView label="Removed" rows={markAllLines(beforeText, "removed")} />
  );
}
