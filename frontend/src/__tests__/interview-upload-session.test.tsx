// @vitest-environment jsdom
//
// HRP-1425: the upload zone acknowledges each part and aborts a cancelled
// upload through `api`. Both used to be bare fetches: an access token that
// ran out in the middle of a long recording was never refreshed for them.

import { NextIntlClientProvider } from "next-intl";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import enMessages from "../../messages/en.json";
import { InterviewUploadZone } from "@/components/recruitment/interview-upload-zone";

(
  globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }
).IS_REACT_ACT_ENVIRONMENT = true;

const toast = vi.hoisted(() => ({
  success: vi.fn(),
  error: vi.fn(),
  message: vi.fn(),
}));
vi.mock("sonner", () => ({ toast }));

interface Call {
  method: string;
  path: string;
  headers: Record<string, string>;
  body: unknown;
  keepalive?: boolean;
}

const UPLOAD = "/recruitment/interviews/iv-1/upload";
const S3 = "https://s3.test/part";

let container: HTMLDivElement;
let root: Root;
let calls: Call[];
/** Answers a request by "METHOD path"; the default is a healthy upload. */
let override: (call: Call) => Response | Promise<Response> | undefined;
const onUploaded = vi.fn();

const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status });

function healthy({ method, path }: Call): Response {
  if (path === S3) {
    return new Response(null, { status: 200, headers: { ETag: '"e"' } });
  }
  switch (`${method} ${path}`) {
    case `POST ${UPLOAD}/init`:
      return json({
        upload_id: "up-1",
        session_id: "s-1",
        part_size: 4,
        total_parts: 2,
      });
    case `POST ${UPLOAD}/part-url`:
      return json({ url: S3 });
    case `PATCH ${UPLOAD}/up-1`:
      return new Response(null, { status: 204 });
    case `POST ${UPLOAD}/complete`:
      return json({ id: "iv-1" });
    case `POST ${UPLOAD}/abort`:
      return json({});
  }
  throw new Error(`unexpected request: ${method} ${path}`);
}

const made = (method: string, path: string) =>
  calls.filter((c) => c.method === method && c.path === path);
const acks = () => made("PATCH", `${UPLOAD}/up-1`);

const el = (testId: string) =>
  container.querySelector<HTMLElement>(`[data-testid="${testId}"]`)!;

/** Pick a six-byte recording: two parts, of four bytes and of two. */
async function pick() {
  const input = el("recruitment-interview-input-file") as HTMLInputElement;
  const file = new File(["abcdef"], "call.mp3", { type: "audio/mpeg" });
  Object.defineProperty(input, "files", { value: [file], configurable: true });
  await act(async () => {
    input.dispatchEvent(new Event("change", { bubbles: true }));
  });
}

const until = (check: () => void) => act(() => vi.waitFor(check));

beforeEach(async () => {
  calls = [];
  override = () => undefined;
  vi.clearAllMocks();
  localStorage.clear();
  localStorage.setItem("access_token", "old");
  localStorage.setItem("refresh_token", "r-old");
  vi.stubGlobal("fetch", async (url: string, init: RequestInit = {}) => {
    const call: Call = {
      method: init.method ?? "GET",
      path: url === S3 ? url : url.split("/api")[1].split("?")[0],
      headers: { ...(init.headers as Record<string, string>) },
      body: typeof init.body === "string" ? JSON.parse(init.body) : undefined,
      keepalive: init.keepalive,
    };
    calls.push(call);
    return (await override(call)) ?? healthy(call);
  });
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
  await act(async () =>
    root.render(
      <NextIntlClientProvider locale="en" messages={enMessages}>
        <InterviewUploadZone
          interviewId="iv-1"
          interviewType="audio"
          consentSigned
          onUploaded={onUploaded}
        />
      </NextIntlClientProvider>,
    ),
  );
});

afterEach(() => {
  act(() => root.unmount());
  container.remove();
  vi.unstubAllGlobals();
});

describe("acknowledging a part (HRP-1425)", () => {
  it("sends the running offset with every part", async () => {
    await pick();
    await until(() => expect(onUploaded).toHaveBeenCalled());
    expect(acks().map((c) => [c.headers["Upload-Offset"], c.body])).toEqual([
      ["4", { part_number: 1, etag: "e", size: 4 }],
      ["6", { part_number: 2, etag: "e", size: 2 }],
    ]);
  });

  it("refreshes a token that ran out mid-upload and goes on", async () => {
    override = (c) => {
      if (c.path === "/auth/refresh") {
        return json({ access_token: "new", refresh_token: "r-new" });
      }
      if (c.method === "PATCH" && c.headers.Authorization !== "Bearer new") {
        return json({ detail: "expired" }, 401);
      }
    };
    await pick();
    await until(() => expect(onUploaded).toHaveBeenCalled());
    expect(
      acks().map((c) => [c.headers.Authorization, c.headers["Upload-Offset"]]),
    ).toEqual([
      ["Bearer old", "4"],
      ["Bearer new", "4"],
      ["Bearer new", "6"],
    ]);
    expect(toast.error).not.toHaveBeenCalled();
  });

  it("goes to /login when the token cannot be refreshed", async () => {
    // jsdom has no navigation: stand in for the location it assigns to.
    const location = { href: "http://localhost/", protocol: "http:" };
    vi.stubGlobal("location", location);
    override = (c) =>
      c.path === "/auth/refresh" || c.method === "PATCH"
        ? json({ detail: "expired" }, 401)
        : undefined;
    await pick();
    await until(() => expect(location.href).toBe("/login"));
    expect(localStorage.getItem("access_token")).toBeNull();
    // The upload stops where it was: no complete, no error of its own.
    expect(made("POST", `${UPLOAD}/complete`)).toEqual([]);
    expect(toast.error).not.toHaveBeenCalled();
  });

  it.each([402, 404, 410, 500])(
    "a refused acknowledgement (%i) does not stop the upload",
    async (status) => {
      override = (c) =>
        c.method === "PATCH" ? json({ detail: "no" }, status) : undefined;
      await pick();
      await until(() => expect(onUploaded).toHaveBeenCalled());
      expect(acks()).toHaveLength(2);
      expect(made("POST", `${UPLOAD}/complete`)[0].body).toMatchObject({
        parts: [
          { part_number: 1, etag: "e" },
          { part_number: 2, etag: "e" },
        ],
      });
      expect(toast.error).not.toHaveBeenCalled();
    },
  );
});

describe("an upload the cleanup has dropped (HRP-1423)", () => {
  const partRefused = (c: Call) =>
    c.path === S3 ? new Response(null, { status: 404 }) : undefined;
  const completeRefused = (status: number, detail: string) => (c: Call) =>
    c.path === `${UPLOAD}/complete` ? json({ detail }, status) : undefined;
  const outOfDate = enMessages.recruitment.uploadSessionExpired;

  it.each([
    { name: "part refused", abort: "expired", refuse: partRefused, says: outOfDate },
    {
      name: "complete refused",
      abort: "expired",
      refuse: completeRefused(503, "Object storage is not configured"),
      says: outOfDate,
    },
    {
      name: "storage failed, session alive",
      abort: "aborted",
      refuse: partRefused,
      says: "S3 PUT failed (HTTP 404)",
    },
    {
      name: "refused for another reason",
      abort: "expired",
      refuse: completeRefused(409, "Interview archived"),
      says: "Interview archived",
    },
  ])("$name: the reason shown is the right one", async (row) => {
    override = (c) =>
      c.path === `${UPLOAD}/abort`
        ? json({ status: row.abort })
        : row.refuse(c);
    await pick();
    await act(() =>
      vi.waitFor(() => expect(toast.error).toHaveBeenCalled(), 5000),
    );
    expect(toast.error.mock.calls).toEqual([[row.says]]);
    expect(onUploaded).not.toHaveBeenCalled();
    // Back to picking a file, with nothing left to resume.
    expect(el("recruitment-interview-dropzone")).not.toBeNull();
    expect(localStorage.getItem("hrp202-upload:iv-1")).toBeNull();
  });
});

describe("cancelling an upload (HRP-1425)", () => {
  it.each([200, 500])(
    "sends one abort that outlives the page; an answer of %i stays silent",
    async (status) => {
      const unhandled = vi.fn();
      process.on("unhandledRejection", unhandled);
      let finishPart = () => {};
      override = (c) => {
        if (c.path === S3) {
          return new Promise((resolve) => {
            finishPart = () => resolve(healthy(c));
          });
        }
        if (c.path === `${UPLOAD}/abort`) return json({ detail: "no" }, status);
      };
      await pick();
      await until(() => expect(made("PUT", S3)).toHaveLength(1));

      await act(async () => el("recruitment-interview-btn-cancel").click());
      await act(async () => finishPart());
      // The zone is back to picking a file.
      await until(() =>
        expect(el("recruitment-interview-dropzone")).not.toBeNull(),
      );
      await new Promise((resolve) => setTimeout(resolve, 0));

      const aborts = made("POST", `${UPLOAD}/abort`);
      expect(aborts).toHaveLength(1);
      expect(aborts[0]).toMatchObject({
        body: { upload_id: "up-1" },
        keepalive: true,
      });
      expect(made("POST", `${UPLOAD}/complete`)).toEqual([]);
      process.off("unhandledRejection", unhandled);
      expect(unhandled).not.toHaveBeenCalled();
    },
  );
});
