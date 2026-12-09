import { createContext, useContext, useEffect, useState, type ReactNode } from "react";

/**
 * Counts the A4 pages a CV text takes in the PDF export. An aborted `signal`
 * lets a count that has not started yet be skipped.
 */
export type CvPageCounter = (content: string, signal?: AbortSignal) => Promise<number>;

const CvPageCounterContext = createContext<CvPageCounter | null>(null);

/**
 * Gives whole-CV cards a page counter. The page passes `countCvPdfPages`
 * (`features/cv-pdf`): a feature never imports another feature. Without a
 * provider the cards show no page count.
 */
export function CvPageCounterProvider({
  counter,
  children,
}: {
  counter: CvPageCounter;
  children: ReactNode;
}) {
  return (
    <CvPageCounterContext.Provider value={counter}>{children}</CvPageCounterContext.Provider>
  );
}

export type CvPageCount =
  | { status: "idle" | "loading" | "error" }
  | { status: "done"; pages: number };

/**
 * The page count of `content`, counted after the card has painted (the
 * render is heavy) and only with a counter provided. Errors stay quiet.
 */
export function useCvPageCount(content: string): CvPageCount {
  const counter = useContext(CvPageCounterContext);
  const [count, setCount] = useState<CvPageCount>({ status: "idle" });

  useEffect(() => {
    if (!counter) return;
    const controller = new AbortController();
    setCount({ status: "loading" });
    const timer = setTimeout(() => {
      counter(content, controller.signal).then(
        (pages) => !controller.signal.aborted && setCount({ status: "done", pages }),
        () => !controller.signal.aborted && setCount({ status: "error" }),
      );
    }, 0);
    return () => {
      // Unmounted (left the chat, card decided): a queued render is skipped.
      controller.abort();
      clearTimeout(timer);
    };
  }, [counter, content]);

  return counter ? count : { status: "idle" };
}
