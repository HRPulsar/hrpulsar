// @vitest-environment jsdom
//
// HRP-989 REDO 12.11 — after "Start export" the request stayed "Processing"
// until F5, although the worker had finished it. The page polls the history
// while a request is in flight and stops once none is, so "Completed" and
// the JSON link appear on their own. Both entry points (the candidate card
// and /recruitment/gdpr) land on this one page.

import { NextIntlClientProvider } from "next-intl";
import { act, Suspense } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import enMessages from "../../messages/en.json";

type Row = { id: string; status: string; file_url: string | null };
// One entry per GET of the history: rows, a failure, or a promise the test
// resolves later (a slow poll).
type Response = Row[] | Error | Promise<Row[]>;

let responses: Response[] = [];
let listCalls = 0;

function page_of(rows: Row[]) {
  return {
    items: rows.map((r) => ({
      subject_type: "candidate",
      subject_id: "cand-1",
      expires_at: null,
      requested_by: null,
      error: null,
      created_at: "2026-11-12T17:50:00Z",
      ...r,
    })),
    total: rows.length,
  };
}

vi.mock("@/lib/api", () => ({
  api: {
    get: vi.fn(() => {
      const next = responses[Math.min(listCalls, responses.length - 1)];
      listCalls += 1;
      if (next instanceof Error) return Promise.reject(next);
      return Promise.resolve(next).then(page_of);
    }),
    post: vi.fn(() => Promise.resolve({ id: "b2b2b2b2-new", file_url: null })),
  },
}));

vi.mock("@/hooks/use-permissions", () => ({
  usePermissions: () => ({ isAdmin: true, isHr: false }),
}));

vi.mock("@/components/recruitment", () => ({
  RecruitmentBreadcrumbs: () => null,
}));

vi.mock("sonner", () => ({
  toast: Object.assign(vi.fn(), { success: vi.fn(), error: vi.fn() }),
}));

const page = await import(
  "@/app/(dashboard)/recruitment/candidates/[id]/gdpr/page"
);

const processing: Row = { id: "961c77be-1", status: "processing", file_url: null };
const completed: Row = {
  id: "961c77be-1",
  status: "completed",
  file_url: "http://files.example/export.json",
};

let container: HTMLDivElement;
let root: Root;

beforeEach(() => {
  vi.useFakeTimers();
  listCalls = 0;
  responses = [];
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
});

afterEach(() => {
  act(() => root.unmount());
  container.remove();
  vi.useRealTimers();
});

async function tick(ms: number) {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(ms);
  });
}

async function mount() {
  await act(async () => {
    root.render(
      <NextIntlClientProvider locale="en" messages={enMessages}>
        <Suspense fallback={null}>
          <page.default params={Promise.resolve({ id: "cand-1" })} />
        </Suspense>
      </NextIntlClientProvider>,
    );
  });
  await tick(0);
}

const row = (requestId: string) =>
  container.querySelector(`[data-testid="gdpr-request-${requestId}"]`);

const downloadLink = () =>
  Array.from(container.querySelectorAll("a")).find(
    (a) => a.textContent === enMessages.recruitment.gdprDownloadJson,
  );

describe("GDPR export history (HRP-989)", () => {
  it("shows Completed and the JSON link without a reload", async () => {
    responses = [[processing], [completed]];
    await mount();
    expect(listCalls).toBe(1);
    expect(downloadLink()).toBeUndefined();

    await tick(3000);
    expect(listCalls).toBe(2);
    expect(downloadLink()?.getAttribute("href")).toBe(completed.file_url);
    expect(container.textContent).toContain(
      enMessages.recruitment.processingStatusCompleted,
    );
  });

  it("keeps polling while the export is processing and stops after", async () => {
    responses = [[processing], [processing], [completed]];
    await mount();
    await tick(3000);
    expect(listCalls).toBe(2);
    await tick(3000);
    expect(listCalls).toBe(3);

    await tick(30000);
    expect(listCalls).toBe(3);
  });

  it("keeps the row and the poll through a failed tick", async () => {
    responses = [[processing], new Error("502 Bad Gateway"), [completed]];
    await mount();
    await tick(3000);
    expect(listCalls).toBe(2);
    expect(row(processing.id)).not.toBeNull();

    await tick(3000);
    expect(listCalls).toBe(3);
    expect(downloadLink()?.getAttribute("href")).toBe(completed.file_url);
  });

  it("ignores a poll answer older than the export just started", async () => {
    let answerSlowPoll: (rows: Row[]) => void = () => {};
    const slowPoll = new Promise<Row[]>((resolve) => {
      answerSlowPoll = resolve;
    });
    const fresh: Row = { id: "b2b2b2b2-new", status: "processing", file_url: null };
    responses = [[processing], slowPoll, [fresh, processing]];
    await mount();
    await tick(3000); // the poll leaves and hangs
    expect(listCalls).toBe(2);

    await act(async () => {
      container
        .querySelector<HTMLButtonElement>('[data-testid="gdpr-btn-export"]')!
        .click();
    });
    await tick(0);
    expect(listCalls).toBe(3);
    expect(row(fresh.id)).not.toBeNull();

    await act(async () => {
      answerSlowPoll([processing]);
    });
    await tick(0);
    expect(row(fresh.id)).not.toBeNull();
  });

  it("never polls when nothing is in flight", async () => {
    responses = [[completed]];
    await mount();
    await tick(30000);
    expect(listCalls).toBe(1);
  });
});
