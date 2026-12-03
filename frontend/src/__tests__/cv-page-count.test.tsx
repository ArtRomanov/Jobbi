import { useState } from "react";
import { render, screen, waitFor } from "@testing-library/react";
import type { ChangeCard } from "@/entities/chat";
import { CvChangeCard, CvPageCounterProvider, type CvPageCounter } from "@/features/chat-interface";
import { getPageCountLabel } from "@/features/chat-interface/lib/card-labels";
import { ToastProvider } from "@/shared/ui";
import { mockChangeCards } from "./mocks/handlers";

// The real react-pdf render is slow in happy-dom: a fake PDF stands in.
const pdfMock = vi.hoisted(() => ({ pages: 2, fail: false, renders: 0 }));
vi.mock("@react-pdf/renderer", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@react-pdf/renderer")>();
  return {
    ...actual,
    pdf: () => ({
      toBlob: async () => {
        pdfMock.renders += 1;
        if (pdfMock.fail) throw new Error("render failed");
        const body = "/Type /Pages\n" + "/Type /Page\n".repeat(pdfMock.pages);
        return new Blob([body]);
      },
    }),
  };
});
vi.mock("@/features/cv-pdf/lib/register-cv-fonts", () => ({
  CV_PDF_FONT_FAMILY: "NotoSans",
  registerCvFonts: () => {},
}));

const WHOLE = mockChangeCards.replaceAll;

function Harness({ initial }: { initial: ChangeCard }) {
  const [card, setCard] = useState<ChangeCard>(initial);
  return <CvChangeCard applicationId="app-1" card={card} number={1} onCardUpdated={setCard} />;
}

function renderCard(counter?: CvPageCounter, card: ChangeCard = WHOLE) {
  const tree = <Harness initial={card} />;
  return render(
    <ToastProvider>
      {counter ? <CvPageCounterProvider counter={counter}>{tree}</CvPageCounterProvider> : tree}
    </ToastProvider>,
  );
}

beforeEach(() => {
  localStorage.setItem("jobbi_token", "test-token");
  pdfMock.pages = 2;
  pdfMock.fail = false;
  pdfMock.renders = 0;
});

describe("getPageCountLabel", () => {
  it("says the count and flags anything over 2 pages", () => {
    expect(getPageCountLabel(1)).toBe("1 page");
    expect(getPageCountLabel(2)).toBe("2 pages");
    expect(getPageCountLabel(3)).toBe("3 pages — over the 2-page limit");
  });
});

describe("whole-CV card page count", () => {
  it("shows the page count of the new CV", async () => {
    const counter = vi.fn<CvPageCounter>().mockResolvedValue(2);
    renderCard(counter);

    expect(await screen.findByText("2 pages")).toBeInTheDocument();
    expect(counter).toHaveBeenCalledWith(WHOLE.after_text);
  });

  it("flags a CV over the 2-page limit", async () => {
    renderCard(vi.fn<CvPageCounter>().mockResolvedValue(3));

    expect(await screen.findByText("3 pages — over the 2-page limit")).toBeInTheDocument();
  });

  it("stays quiet when counting fails or no counter is given", async () => {
    const failing = vi.fn<CvPageCounter>().mockRejectedValue(new Error("no fonts"));
    const { unmount } = renderCard(failing);
    await waitFor(() => expect(failing).toHaveBeenCalled());
    expect(screen.queryByText(/page/)).not.toBeInTheDocument();
    unmount();

    renderCard();
    expect(screen.getByText("Whole CV — change 1")).toBeInTheDocument();
    expect(screen.queryByText(/\d pages?/)).not.toBeInTheDocument();
  });

  it("is not shown on a patch card", async () => {
    const counter = vi.fn<CvPageCounter>().mockResolvedValue(2);
    renderCard(counter, mockChangeCards.replace);

    await new Promise((resolve) => setTimeout(resolve, 10));
    expect(counter).not.toHaveBeenCalled();
  });
});

describe("countCvPdfPages", () => {
  it("counts the rendered PDF's pages and renders each text once", async () => {
    const { countCvPdfPages } = await import("@/features/cv-pdf");
    pdfMock.pages = 3;

    expect(await countCvPdfPages("# A\ncached text")).toBe(3);
    expect(await countCvPdfPages("# A\ncached text")).toBe(3);
    expect(pdfMock.renders).toBe(1);
  });

  it("does not keep a failed render", async () => {
    const { countCvPdfPages } = await import("@/features/cv-pdf");
    pdfMock.fail = true;
    await expect(countCvPdfPages("# B\nfails once")).rejects.toThrow("render failed");

    pdfMock.fail = false;
    expect(await countCvPdfPages("# B\nfails once")).toBe(2);
    expect(pdfMock.renders).toBe(2);
  });
});
