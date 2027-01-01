// @vitest-environment jsdom
//
// HRP-1425: a vacancy attachment the storage does not take is refused with
// the reason. It used to be answered 201 and listed, with its bytes dropped.

import { NextIntlClientProvider } from "next-intl";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import enMessages from "../../messages/en.json";
import { VacancyAttachments } from "@/components/recruitment/vacancy-attachments";

(
  globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }
).IS_REACT_ACT_ENVIRONMENT = true;

const toast = vi.hoisted(() => ({
  success: vi.fn(),
  error: vi.fn(),
  warning: vi.fn(),
}));
vi.mock("sonner", () => ({ toast }));

const MB = 1024 * 1024;

let container: HTMLDivElement;
let root: Root;
let posts: number;
let answer: () => Response;

function fileOf(name: string, type: string, size = 4): File {
  const file = new File(["data"], name, { type });
  Object.defineProperty(file, "size", { value: size });
  return file;
}

async function pick(...files: File[]) {
  const input = container.querySelector<HTMLInputElement>(
    '[data-testid="vacancy-attachments-input"]',
  )!;
  Object.defineProperty(input, "files", { value: files, configurable: true });
  await act(async () => {
    input.dispatchEvent(new Event("change", { bubbles: true }));
  });
  await act(async () => {
    await new Promise((done) => setTimeout(done, 0));
  });
}

const rows = () =>
  container.querySelectorAll('[data-testid^="vacancy-attachment-row-"]');

beforeEach(async () => {
  posts = 0;
  answer = () => new Response("{}", { status: 201 });
  vi.stubGlobal(
    "fetch",
    vi.fn(async (_url: string, init?: RequestInit) => {
      if (init?.method !== "POST") return new Response("[]", { status: 200 });
      posts += 1;
      return answer();
    }),
  );
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
  await act(async () => {
    root.render(
      <NextIntlClientProvider locale="en" messages={enMessages}>
        <VacancyAttachments vacancyId="v-1" canEdit />
      </NextIntlClientProvider>,
    );
  });
});

afterEach(async () => {
  await act(async () => root.unmount());
  container.remove();
  vi.unstubAllGlobals();
  vi.clearAllMocks();
});

describe("vacancy attachment refusals (HRP-1425)", () => {
  it.each([
    ["brief.zip", "application/zip"],
    ["notes.html", "text/html"],
    ["notes.md", "text/markdown"],
  ])("refuses %s by its type before sending it", async (name, type) => {
    await pick(fileOf(name, type));
    expect(toast.error).toHaveBeenCalledWith(
      `${name}: unsupported type (${type})`,
    );
    expect(posts).toBe(0);
  });

  // The limit is MAX_UPLOAD_MB of the deployment: 50 here.
  it("sends a file of any size, the limit is the server's", async () => {
    await pick(fileOf("big.pdf", "application/pdf", 40 * MB));
    expect(posts).toBe(1);
    expect(toast.error).not.toHaveBeenCalled();
  });

  it("names the file and the server's limit when the file is over it", async () => {
    answer = () =>
      new Response(
        JSON.stringify({
          detail: "Attachment exceeds 50 MB limit.",
          code: "vacancy_attachment_too_large",
        }),
        { status: 413 },
      );
    await pick(fileOf("big.pdf", "application/pdf", 60 * MB));
    expect(toast.error).toHaveBeenCalledWith(
      "big.pdf: Attachment exceeds 50 MB limit.",
    );
    expect(rows()).toHaveLength(0);
  });

  it("does not show a limit of its own", () => {
    expect(container.textContent).toContain("0/10");
    expect(container.textContent).not.toContain("MB");
  });

  it("shows the reason of the API's refusal and lists nothing", async () => {
    const reason = "Could not save the file to storage. Please try again.";
    answer = () =>
      new Response(
        JSON.stringify({ detail: reason, code: "storage_upload_failed" }),
        { status: 502 },
      );
    await pick(fileOf("brief.pdf", "application/pdf"));
    expect(toast.error).toHaveBeenCalledWith(`brief.pdf: ${reason}`);
    expect(rows()).toHaveLength(0);
  });

  it("goes on with the other files after a refusal", async () => {
    await pick(
      fileOf("brief.zip", "application/zip"),
      fileOf("brief.pdf", "application/pdf"),
    );
    expect(toast.error).toHaveBeenCalledTimes(1);
    expect(posts).toBe(1);
  });
});
