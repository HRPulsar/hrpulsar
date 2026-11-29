// @vitest-environment jsdom
//
// The demo feedback card (HRP-587, HRP-1158, HRP-1160): a timer card for
// visitors who only browse, a card per value moment — once per kind —
// and the save-access block both carry until an email is left.

import { NextIntlClientProvider } from "next-intl";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import enMessages from "../../messages/en.json";

vi.mock("@/context/auth-context", () => ({
  useAuth: () => ({ user: { tenant_id: "t-demo", tenant_is_demo: true } }),
}));
vi.mock("@/lib/api/feedback", () => ({
  submitFeedback: vi.fn(() => Promise.resolve()),
}));
vi.mock("@/lib/demo", () => ({
  saveDemoAccess: vi.fn(() => Promise.resolve({})),
}));
vi.mock("@/lib/google-ads", () => ({ trackDemoConversion: vi.fn() }));
// Always-ready captcha so Send is live at once.
vi.mock("@/lib/turnstile", () => ({
  TURNSTILE_FAILED_MESSAGE_KEY: "turnstileFailed",
  useTurnstileGate: () => ({
    widget: null,
    token: "tok",
    isReady: true,
    failed: false,
    reset: vi.fn(),
  }),
}));

import {
  DEMO_SAVE_STATE_EVENT,
  DemoFeedbackPopup,
  HIRE_NEED_VACANCY_EVENT,
  OPEN_DEMO_FEEDBACK_EVENT,
} from "@/components/dashboard/demo-feedback-popup";
import { FeedbackDialog } from "@/components/feedback-dialog";
import { MUTATION_EVENT, type MutationEventDetail } from "@/lib/api";
import { submitFeedback } from "@/lib/api/feedback";
import { saveDemoAccess } from "@/lib/demo";

const DELAY = 60_000;
const MOMENT_DELAY = 1_500;

// jsdom's localStorage is unavailable under this vitest setup — same
// in-memory stub the sibling suites use.
function memoryStorage(map: Map<string, string>) {
  return {
    getItem: (k: string) => map.get(k) ?? null,
    setItem: (k: string, v: string) => void map.set(k, String(v)),
    removeItem: (k: string) => void map.delete(k),
    clear: () => map.clear(),
  };
}
const storage = new Map<string, string>();
const session = new Map<string, string>();
vi.stubGlobal("localStorage", memoryStorage(storage));
vi.stubGlobal("sessionStorage", memoryStorage(session));

let container: HTMLDivElement;
let root: Root;

function mount() {
  act(() => {
    root.render(
      <NextIntlClientProvider locale="en" messages={enMessages}>
        <FeedbackDialog />
        <DemoFeedbackPopup />
      </NextIntlClientProvider>,
    );
  });
}

function byTestId(id: string) {
  return document.querySelector(`[data-testid="${id}"]`);
}

function popup() {
  return byTestId("demo-feedback-popup") as HTMLElement | null;
}

function input(id: string) {
  return byTestId(id) as HTMLInputElement;
}

function type(el: HTMLInputElement | HTMLTextAreaElement, value: string) {
  const proto = Object.getPrototypeOf(el);
  act(() => {
    Object.getOwnPropertyDescriptor(proto, "value")!.set!.call(el, value);
    el.dispatchEvent(new Event("input", { bubbles: true }));
  });
}

function click(id: string) {
  act(() => {
    (byTestId(id) as HTMLButtonElement).click();
  });
}

function blur(el: HTMLElement) {
  act(() => {
    el.focus();
    el.blur();
  });
}

async function submit() {
  await act(async () => {
    (byTestId("demo-feedback-submit") as HTMLButtonElement).click();
  });
}

/** A successful request as `request()` reports it, then the card delay. */
function mutate(path: string, data: unknown = {}, method = "POST") {
  act(() => {
    window.dispatchEvent(
      new CustomEvent<MutationEventDetail>(MUTATION_EVENT, {
        detail: { method, path, status: 201, data },
      }),
    );
  });
  act(() => {
    vi.advanceTimersByTime(MOMENT_DELAY);
  });
}

beforeEach(() => {
  vi.useFakeTimers();
  vi.mocked(submitFeedback).mockReset().mockResolvedValue(undefined);
  vi.mocked(saveDemoAccess).mockReset().mockResolvedValue({
    signup_request_id: "s",
    email: "e",
    status: "pending_email_verify",
  });
  storage.clear();
  session.clear();
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
});

afterEach(() => {
  act(() => root.unmount());
  container.remove();
  vi.useRealTimers();
});

describe("timer card (HRP-587, HRP-1158)", () => {
  it("appears after a minute", () => {
    mount();
    act(() => {
      vi.advanceTimersByTime(DELAY - 1);
    });
    expect(popup()).toBeNull();
    act(() => {
      vi.advanceTimersByTime(1);
    });
    expect(popup()?.dataset.context).toBe("survey");
  });

  it("keeps counting across remounts instead of restarting", () => {
    mount();
    act(() => {
      vi.advanceTimersByTime(40_000);
    });
    act(() => root.unmount());
    root = createRoot(container);
    mount();
    act(() => {
      vi.advanceTimersByTime(20_000);
    });
    expect(popup()).not.toBeNull();
  });

  it("never returns once answered or dismissed", () => {
    storage.set("demo_feedback_done:t-demo", "1");
    mount();
    act(() => {
      vi.advanceTimersByTime(DELAY * 2);
    });
    expect(popup()).toBeNull();
  });

  it("asks for an email and offers the save, no other sales contacts", () => {
    mount();
    act(() => {
      vi.advanceTimersByTime(DELAY);
    });
    expect(byTestId("demo-feedback-rating-up")).not.toBeNull();
    expect(byTestId("demo-feedback-input-name")).toBeNull();
    expect(input("demo-feedback-input-email").required).toBe(true);
    expect(input("demo-feedback-save-keep").checked).toBe(false);
  });

  it("is not shown once a value moment happened", () => {
    mount();
    mutate("/pdp", { title: "Plan" });
    click("demo-feedback-dismiss");
    act(() => {
      vi.advanceTimersByTime(DELAY);
    });
    expect(popup()).toBeNull();
  });
});

describe("value moments (HRP-1158)", () => {
  it.each([
    ["/pdp", { title: "Q3 plan", assessment_id: null }, "pdp_created", "Your plan “Q3 plan”"],
    ["/pdp", { title: "Q3 plan", assessment_id: "a-1" }, "pdp_from_assessment", "Your plan “Q3 plan”"],
    ["/assessments", { employee_name: "Will Gapp" }, "assessment_created", "Your assessment: Will Gapp"],
    ["/assessment-groups", { title: "Q4 review" }, "assessment_created", "Your assessment: Q4 review"],
    ["/work/decomposition/sessions/s-1/apply", { created_steps: [] }, "decomposition_applied", "Your process breakdown"],
  ])("%s gives its own card", (path, data, context, heading) => {
    mount();
    mutate(path, data);
    expect(popup()?.dataset.context).toBe(context);
    expect(byTestId("demo-feedback-heading")?.textContent).toBe(heading);
    expect(byTestId("demo-feedback-answer-partly")).not.toBeNull();
  });

  it.each([
    ["PATCH", "/pdp/p-1"],
    ["POST", "/pdp/p-1/comments"],
    ["POST", "/assessments/a-1/status"],
    ["POST", "/work/decomposition/sessions"],
  ])("ignores %s %s", (method, path) => {
    mount();
    mutate(path, {}, method);
    expect(popup()).toBeNull();
  });

  it("waits for the navigation that follows a create", () => {
    mount();
    act(() => {
      window.dispatchEvent(
        new CustomEvent(MUTATION_EVENT, {
          detail: { method: "POST", path: "/pdp", status: 201, data: {} },
        }),
      );
    });
    expect(popup()).toBeNull();
    act(() => {
      vi.advanceTimersByTime(MOMENT_DELAY);
    });
    expect(popup()).not.toBeNull();
  });

  it("asks once per kind", () => {
    mount();
    mutate("/pdp", { title: "One" });
    click("demo-feedback-dismiss");
    expect(storage.get("demo_feedback_done:t-demo:pdp_created")).toBe("1");
    mutate("/pdp", { title: "Two" });
    expect(popup()).toBeNull();
    // Another kind still asks.
    mutate("/assessments", { employee_name: "Will Gapp" });
    expect(popup()?.dataset.context).toBe("assessment_created");
  });

  it("replaces an open timer card and marks it shown", () => {
    mount();
    act(() => {
      vi.advanceTimersByTime(DELAY);
    });
    type(input("demo-feedback-input-message"), "typed on the survey");
    mutate("/pdp", { title: "Plan" });
    expect(popup()?.dataset.context).toBe("pdp_created");
    expect(input("demo-feedback-input-message").value).toBe("");
    expect(storage.get("demo_feedback_done:t-demo")).toBe("1");
  });

  it("an open moment keeps the slot; the other kind is not marked", () => {
    mount();
    mutate("/pdp", { title: "Plan" });
    mutate("/assessments", { employee_name: "Will Gapp" });
    expect(popup()?.dataset.context).toBe("pdp_created");
    click("demo-feedback-dismiss");
    expect(popup()).toBeNull();
    expect(storage.has("demo_feedback_done:t-demo:assessment_created")).toBe(false);
  });
});

describe("the hire need's card asks on its vacancy (HRP-1243)", () => {
  const HIRE = "/work/containers/c-1/gaps/hire-need";
  // The vacancy's "Based on" line loaded (true) or went away (false).
  const line = (here: boolean) =>
    act(() => {
      window.dispatchEvent(new CustomEvent(HIRE_NEED_VACANCY_EVENT, { detail: here }));
    });
  const vacancy = () => line(true);

  it("not on the process page where it was made: the vacancy link stays clear", () => {
    mount();
    mutate(HIRE, { id: "h-1" });
    act(() => {
      vi.advanceTimersByTime(DELAY);
    });
    expect(popup()).toBeNull();
    // Still the visitor's first action: the timer card stays away.
    expect(storage.get("demo_feedback_done:t-demo")).toBe("1");
  });

  it("on the vacancy based on the process", () => {
    mount();
    mutate(HIRE, { id: "h-1" });
    vacancy();
    expect(popup()?.dataset.context).toBe("hire_need_created");
    expect(byTestId("demo-feedback-heading")?.textContent).toBe("Your hire need");
    expect(byTestId("demo-feedback-answer-partly")).not.toBeNull();
  });

  it("survives a reload between the create and the vacancy", () => {
    mount();
    mutate(HIRE, { id: "h-1" });
    act(() => root.unmount());
    root = createRoot(container);
    mount();
    vacancy();
    expect(popup()?.dataset.context).toBe("hire_need_created");
  });

  it("not on a vacancy before any hire need was made", () => {
    mount();
    vacancy();
    expect(popup()).toBeNull();
  });

  it("once: a second vacancy does not ask again", () => {
    mount();
    mutate(HIRE, { id: "h-1" });
    vacancy();
    click("demo-feedback-dismiss");
    vacancy();
    expect(popup()).toBeNull();
    mutate(HIRE, { id: "h-2" });
    vacancy();
    expect(popup()).toBeNull();
  });

  it("the create takes down an open timer card that would cover the link", () => {
    mount();
    act(() => {
      vi.advanceTimersByTime(DELAY);
    });
    expect(popup()?.dataset.context).toBe("survey");
    mutate(HIRE, { id: "h-1" });
    expect(popup()).toBeNull();
    vacancy();
    expect(popup()?.dataset.context).toBe("hire_need_created");
  });

  it("a card of another kind keeps the slot and hands it over on the vacancy, once", () => {
    mount();
    mutate("/pdp", { title: "Plan" });
    // The create leaves the other card alone: its question is its own.
    mutate(HIRE, { id: "h-1" });
    expect(popup()?.dataset.context).toBe("pdp_created");
    vacancy();
    expect(popup()?.dataset.context).toBe("pdp_created");
    click("demo-feedback-dismiss");
    expect(popup()?.dataset.context).toBe("hire_need_created");
    click("demo-feedback-dismiss");
    expect(popup()).toBeNull();
    vacancy();
    expect(popup()).toBeNull();
  });

  it("an other card closed after leaving the vacancy waits for the next vacancy", () => {
    mount();
    mutate("/pdp", { title: "Plan" });
    mutate(HIRE, { id: "h-1" });
    vacancy();
    line(false);
    click("demo-feedback-dismiss");
    expect(popup()).toBeNull();
    vacancy();
    expect(popup()?.dataset.context).toBe("hire_need_created");
  });

  it("asks even where storage keeps nothing", () => {
    const denied = () => {
      throw new Error("storage denied");
    };
    vi.stubGlobal("localStorage", { getItem: denied, setItem: denied, removeItem: denied, clear: denied });
    try {
      mount();
      mutate(HIRE, { id: "h-1" });
      expect(popup()).toBeNull();
      vacancy();
      expect(popup()?.dataset.context).toBe("hire_need_created");
      // Asked once: the next vacancy does not ask again.
      click("demo-feedback-dismiss");
      line(false);
      vacancy();
      expect(popup()).toBeNull();
    } finally {
      vi.stubGlobal("localStorage", memoryStorage(storage));
    }
  });
});

describe("sending a moment card", () => {
  it("sends the answer with its context", async () => {
    mount();
    mutate("/pdp", { title: "Q3 plan", assessment_id: "a-1" });
    click("demo-feedback-answer-partly");
    type(input("demo-feedback-input-message"), "Deadlines are missing");
    type(input("demo-feedback-input-email"), "anna@company.com");
    await submit();
    expect(vi.mocked(submitFeedback).mock.calls[0][0]).toMatchObject({
      source: "demo",
      context: "pdp_from_assessment",
      context_title: "Q3 plan",
      answer: "partly",
      message: "Deadlines are missing",
      contact_email: "anna@company.com",
      contact_name: null,
    });
    // HRP-1130: the email alone is no account request any more.
    expect(saveDemoAccess).not.toHaveBeenCalled();
    expect(popup()).toBeNull();
    // Closed without saving: the banner may now remind.
    expect(storage.get("demo_save_skipped:t-demo")).toBe("1");
  });

  it("the save alone sends only save access, keeping the data", async () => {
    mount();
    mutate("/pdp", { title: "Plan" });
    type(input("demo-feedback-input-email"), "anna@company.com");
    click("demo-feedback-save-keep");
    await submit();
    expect(submitFeedback).not.toHaveBeenCalled();
    expect(vi.mocked(saveDemoAccess).mock.calls[0][0]).toMatchObject({
      email: "anna@company.com",
      first_name: null,
      keep_demo_data: true,
      turnstile_token: "tok",
    });
    expect(popup()).toBeNull();
    expect(storage.get("demo_saved:t-demo")).toBe("1");
    expect(storage.has("demo_save_skipped:t-demo")).toBe(false);
  });

  it("answer and email go together, tied in Slack by the email", async () => {
    mount();
    mutate("/assessments", { employee_name: "Will Gapp" });
    click("demo-feedback-answer-yes");
    type(input("demo-feedback-input-email"), "anna@company.com");
    click("demo-feedback-save-keep");
    type(input("demo-feedback-save-name"), "Anna");
    await submit();
    expect(vi.mocked(submitFeedback).mock.calls[0][0]).toMatchObject({
      answer: "yes",
      contact_email: "anna@company.com",
      contact_name: "Anna",
    });
    expect(vi.mocked(saveDemoAccess).mock.calls[0][0]).toMatchObject({
      first_name: "Anna",
    });
  });

  it("keeps the card on a half failure and retries only that half", async () => {
    vi.mocked(saveDemoAccess).mockRejectedValueOnce(new Error("Try again later"));
    mount();
    mutate("/pdp", { title: "Plan" });
    click("demo-feedback-answer-no");
    type(input("demo-feedback-input-email"), "anna@company.com");
    click("demo-feedback-save-keep");
    await submit();
    expect(popup()).not.toBeNull();
    expect(byTestId("demo-feedback-error")?.textContent).toContain("Try again later");

    await submit();
    expect(submitFeedback).toHaveBeenCalledTimes(1);
    expect(saveDemoAccess).toHaveBeenCalledTimes(2);
    expect(popup()).toBeNull();
  });

  it("drops the save block once an email was left anywhere", () => {
    mount();
    act(() => {
      storage.set("demo_saved:t-demo", "1");
      window.dispatchEvent(new Event(DEMO_SAVE_STATE_EVENT));
    });
    mutate("/pdp", { title: "Plan" });
    expect(popup()).not.toBeNull();
    expect(byTestId("demo-feedback-save")).toBeNull();
  });
});

describe("Talk to us (HRP-587)", () => {
  it("opens at once from the banner button, even after a dismissal", () => {
    storage.set("demo_feedback_done:t-demo", "1");
    mount();
    expect(popup()).toBeNull();
    act(() => {
      window.dispatchEvent(new Event(OPEN_DEMO_FEEDBACK_EVENT));
    });
    expect(popup()).not.toBeNull();
  });

  it("asks for contacts, not for a rating or a save", () => {
    mount();
    act(() => {
      window.dispatchEvent(new Event(OPEN_DEMO_FEEDBACK_EVENT));
    });
    expect(byTestId("demo-feedback-rating-up")).toBeNull();
    expect(byTestId("demo-feedback-save")).toBeNull();
    expect(byTestId("demo-feedback-input-name")).not.toBeNull();
    // Off unless the site turns it on — the flagship has no phone field.
    expect(byTestId("demo-feedback-input-phone")).toBeNull();
    expect(input("demo-feedback-input-email").required).toBe(true);
  });

  it("offers a phone field where the site enables it", () => {
    window.__ENV__ = { NEXT_PUBLIC_DEMO_CONTACT_PHONE: "true" };
    try {
      mount();
      act(() => {
        window.dispatchEvent(new Event(OPEN_DEMO_FEEDBACK_EVENT));
      });
      // HRP-1130: the phone rides along, it does not replace the email.
      type(input("demo-feedback-input-phone"), "+7 900 000-00-00");
      expect(input("demo-feedback-input-email").required).toBe(true);
    } finally {
      delete window.__ENV__;
    }
  });

  it("carries the email to the card that follows, never the save", async () => {
    mount();
    act(() => {
      window.dispatchEvent(new Event(OPEN_DEMO_FEEDBACK_EVENT));
    });
    type(input("demo-feedback-input-email"), "anna@company.com");
    await submit();
    expect(vi.mocked(submitFeedback).mock.calls[0][0]).toMatchObject({
      contact_email: "anna@company.com",
    });
    mutate("/pdp", { title: "Plan" });
    // HRP-1130 review: the email is asked once per tab, not on every card.
    expect(input("demo-feedback-input-email").value).toBe("anna@company.com");
    expect(input("demo-feedback-save-keep").checked).toBe(false);
  });

  it("a moment that comes meanwhile waits for the request to close", async () => {
    mount();
    act(() => {
      window.dispatchEvent(new Event(OPEN_DEMO_FEEDBACK_EVENT));
    });
    mutate("/pdp", { title: "Plan" });
    expect(popup()?.dataset.context).toBe("contact");
    click("demo-feedback-dismiss");
    expect(popup()?.dataset.context).toBe("pdp_created");
  });
});

describe("the email is required on every card (HRP-1130)", () => {
  function openTalkToUs() {
    act(() => {
      window.dispatchEvent(new Event(OPEN_DEMO_FEEDBACK_EVENT));
    });
  }

  it("Talk to us: no error on open, one on Send, nothing sent", async () => {
    mount();
    openTalkToUs();
    type(input("demo-feedback-input-message"), "Call me about pricing");
    expect(byTestId("demo-feedback-email-error")).toBeNull();
    await submit();
    expect(byTestId("demo-feedback-email-error")?.textContent).toBe(
      enMessages.feedback.emailRequired,
    );
    expect(input("demo-feedback-input-email").getAttribute("aria-invalid")).toBe(
      "true",
    );
    expect(submitFeedback).not.toHaveBeenCalled();
    expect(popup()).not.toBeNull();
  });

  it("a malformed email shows the error after the first blur", async () => {
    mount();
    openTalkToUs();
    const email = input("demo-feedback-input-email");
    type(email, "anna@company");
    expect(byTestId("demo-feedback-email-error")).toBeNull();
    blur(email);
    expect(byTestId("demo-feedback-email-error")).not.toBeNull();
    type(email, "anna@company.com");
    expect(byTestId("demo-feedback-email-error")).toBeNull();
    await submit();
    expect(vi.mocked(submitFeedback).mock.calls[0][0]).toMatchObject({
      contact_email: "anna@company.com",
    });
  });

  it("a phone alone is not enough where the site offers it", async () => {
    window.__ENV__ = { NEXT_PUBLIC_DEMO_CONTACT_PHONE: "true" };
    try {
      mount();
      openTalkToUs();
      type(input("demo-feedback-input-phone"), "+7 900 000-00-00");
      await submit();
      expect(byTestId("demo-feedback-email-error")).not.toBeNull();
      expect(submitFeedback).not.toHaveBeenCalled();
    } finally {
      delete window.__ENV__;
    }
  });

  it("the timer card does not send a rating without an email", async () => {
    mount();
    act(() => {
      vi.advanceTimersByTime(DELAY);
    });
    click("demo-feedback-rating-down");
    await submit();
    expect(byTestId("demo-feedback-email-error")).not.toBeNull();
    expect(submitFeedback).not.toHaveBeenCalled();
    type(input("demo-feedback-input-email"), "anna@company.com");
    await submit();
    expect(vi.mocked(submitFeedback).mock.calls[0][0]).toMatchObject({
      context: "timer",
      rating: "down",
      contact_email: "anna@company.com",
    });
  });

  it("a moment card does not send an answer without an email", async () => {
    mount();
    mutate("/pdp", { title: "Plan" });
    click("demo-feedback-answer-no");
    await submit();
    expect(byTestId("demo-feedback-email-error")).not.toBeNull();
    expect(submitFeedback).not.toHaveBeenCalled();
    expect(saveDemoAccess).not.toHaveBeenCalled();
  });
});

describe("review follow-ups (HRP-1130)", () => {
  it("a Send with nothing to send says why", () => {
    mount();
    mutate("/pdp", { title: "Plan" });
    type(input("demo-feedback-input-email"), "anna@company.com");
    expect((byTestId("demo-feedback-submit") as HTMLButtonElement).disabled).toBe(true);
    expect(byTestId("demo-feedback-submit-hint")?.getAttribute("aria-label")).toBe(
      enMessages.feedback.demoSendNeedsContentOrSave,
    );
    click("demo-feedback-answer-yes");
    expect(byTestId("demo-feedback-submit-hint")).toBeNull();
    expect((byTestId("demo-feedback-submit") as HTMLButtonElement).disabled).toBe(false);
  });

  it("a card's email fills the next card too", async () => {
    mount();
    mutate("/pdp", { title: "Plan" });
    click("demo-feedback-answer-yes");
    type(input("demo-feedback-input-email"), "anna@company.com");
    await submit();
    mutate("/assessments", { employee_name: "Will Gapp" });
    expect(input("demo-feedback-input-email").value).toBe("anna@company.com");
  });

  it("the header's ? opens the demo card inside a sandbox", () => {
    mount();
    click("header-btn-feedback");
    expect(popup()?.dataset.context).toBe("contact");
    expect(byTestId("feedback-dialog")).toBeNull();
  });
});
