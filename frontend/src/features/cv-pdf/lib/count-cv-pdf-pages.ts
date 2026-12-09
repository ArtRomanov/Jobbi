import { createElement } from "react";

/** A rendered PDF has one `/Type /Page` object per page (`/Pages` is the tree). */
const PAGE_OBJECT = /\/Type\s*\/Page(?!s)/g;

// One count per CV text: a history reload or a re-render asks again.
const MAX_CACHED = 20;
const cache = new Map<string, Promise<number>>();
// Renders run one at a time: react-pdf lays out on the main thread.
let queue: Promise<unknown> = Promise.resolve();

/** Pages of a PDF file's bytes. */
export function countPdfPages(bytes: ArrayBuffer): number {
  const text = new TextDecoder("latin1").decode(bytes);
  return text.match(PAGE_OBJECT)?.length ?? 0;
}

async function render(content: string): Promise<number> {
  const [{ pdf }, { CvTextDocument }, { registerCvFonts }] = await Promise.all([
    import("@react-pdf/renderer"),
    import("../ui/cv-text-document"),
    import("./register-cv-fonts"),
  ]);
  registerCvFonts();
  const element = createElement(CvTextDocument, { name: "CV", content });
  // eslint-disable-next-line @typescript-eslint/no-explicit-any -- react-pdf types don't match React 18 exactly
  const blob = await pdf(element as any).toBlob();
  return countPdfPages(await blob.arrayBuffer());
}

/**
 * How many A4 pages the CV text takes in "Export PDF" (the same document
 * and fonts). react-pdf, the document and the fonts load lazily, renders run
 * one at a time, and the result is cached per text. A failed render rejects
 * and is not cached. When `signal` is aborted before the render's turn
 * (the card unmounted), the render is skipped and the promise rejects.
 */
export function countCvPdfPages(content: string, signal?: AbortSignal): Promise<number> {
  const cached = cache.get(content);
  if (cached) return cached;
  const result = queue.then(() => {
    if (signal?.aborted) throw new DOMException("Page count skipped", "AbortError");
    return render(content);
  });
  queue = result.catch(() => undefined);
  cache.set(content, result);
  result.catch(() => {
    // Only this request's own entry: a newer one for the same text stays.
    if (cache.get(content) === result) cache.delete(content);
  });
  if (cache.size > MAX_CACHED) {
    const oldest = cache.keys().next().value;
    if (oldest !== undefined) cache.delete(oldest);
  }
  return result;
}
