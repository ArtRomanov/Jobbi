import { createContext, useContext, useEffect, useState, type ReactNode } from "react";

/** Counts the A4 pages a CV text takes in the PDF export. */
export type CvPageCounter = (content: string) => Promise<number>;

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
    let cancelled = false;
    setCount({ status: "loading" });
    const timer = setTimeout(() => {
      counter(content).then(
        (pages) => !cancelled && setCount({ status: "done", pages }),
        () => !cancelled && setCount({ status: "error" }),
      );
    }, 0);
    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
  }, [counter, content]);

  return counter ? count : { status: "idle" };
}
