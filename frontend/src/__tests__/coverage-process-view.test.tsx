// @vitest-environment jsdom
//
// HRP-1294: the step panel over the view - which Esc closes it, and the
// table's next-action button opening a step without closing the one open.

import { NextIntlClientProvider } from "next-intl";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import enMessages from "../../messages/en.json";
import { escClosesPanel } from "@/components/coverage/coverage-tab";
import { ProcessTable } from "@/components/coverage/process-table";
import type { Coverage, CoverageStep } from "@/lib/api/work";

let container: HTMLDivElement;
let root: Root;

beforeEach(() => {
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
});

afterEach(() => {
  act(() => root.unmount());
  container.remove();
});

describe("escClosesPanel", () => {
  function esc(target: HTMLElement, prevented = false): KeyboardEvent {
    container.appendChild(target);
    const e = new KeyboardEvent("keydown", { key: "Escape", bubbles: true, cancelable: true });
    if (prevented) e.preventDefault();
    target.dispatchEvent(e);
    return e;
  }

  it("closes the panel on Esc from a card or a button", () => {
    expect(escClosesPanel(esc(document.createElement("button")))).toBe(true);
  });

  it("leaves it open on any other key, and when something over it took the Esc", () => {
    const tab = new KeyboardEvent("keydown", { key: "Tab" });
    expect(escClosesPanel(tab)).toBe(false);
    expect(escClosesPanel(esc(document.createElement("button"), true))).toBe(false);
  });

  it("leaves it open while the Esc is a field's: text, a text area, an editable block, an open list or menu", () => {
    const editable = document.createElement("div");
    editable.setAttribute("contenteditable", "true");
    const option = document.createElement("div");
    const list = document.createElement("div");
    list.setAttribute("role", "listbox");
    list.appendChild(option);
    const item = document.createElement("div");
    const menu = document.createElement("div");
    menu.setAttribute("role", "menu");
    menu.appendChild(item);
    container.append(list, menu);
    const input = (type?: string) => {
      const el = document.createElement("input");
      if (type) el.setAttribute("type", type);
      return el;
    };
    const textLike = [undefined, "text", "search", "email", "number", "url", "tel", "password", "date", "time"];
    for (const el of [...textLike.map(input), document.createElement("textarea"), document.createElement("select"), editable])
      expect(escClosesPanel(esc(el))).toBe(false);
    // A tick box, a radio or a button input keeps no text: Esc closes the panel.
    for (const type of ["checkbox", "radio", "button", "submit"]) expect(escClosesPanel(esc(input(type)))).toBe(true);
    for (const el of [option, item]) {
      const e = new KeyboardEvent("keydown", { key: "Escape", bubbles: true });
      el.dispatchEvent(e);
      expect(escClosesPanel(e)).toBe(false);
    }
  });
});

const step = (id: string): CoverageStep => ({
  step_id: id,
  position: 1,
  title: "Approve the payment",
  state: "accepted",
  codes: ["P6"],
  required_codes: ["P6"],
  in_scope: true,
  mode: "blocked_judgment",
  quality: "no",
  verdict: "gap",
  agent: null,
  human: null,
  human_backup: false,
  executors: [],
  accountable: null,
  needs_accountable: false,
  gap_label: null,
  hours_per_year: null,
  hire_need: null,
  skill_status: "none",
  tentative: false,
  review_human_share: null,
  todo: "no_owner",
});

describe("the table's next-action button", () => {
  it("opens its step without toggling it, where the row's click toggles", async () => {
    const coverage = {
      container_id: "c-1",
      status: "active",
      mapping_pending: false,
      candidate_step_ids: [],
      shares: { moves: 0, to_review: 0, stays: 0 },
      hours: { total: 0, moves: 0, to_review: 0, stays: 0, unestimated: 0, to_review_after: 0, freed: 0, automated: 0 },
      quality: { no: 0, draft: 0, strong: 0, better_than_human: 0 },
      hourly_rate: null,
      hourly_rate_currency: null,
      money: null,
      review_human_share_default: 50,
      steps: [step("s1")],
    } satisfies Coverage;
    const onSelect = vi.fn();
    const onOpen = vi.fn();
    await act(async () => {
      root.render(
        <NextIntlClientProvider locale="en" messages={enMessages}>
          <ProcessTable
            coverage={coverage}
            ctx={{ candidates: new Set(), botsRequired: true }}
            focus={null}
            selected="s1"
            openItems={1}
            onSelect={onSelect}
            onOpen={onOpen}
          />
        </NextIntlClientProvider>,
      );
    });

    await act(async () => document.querySelector<HTMLElement>('[data-testid="coverage-btn-next-s1"]')!.click());
    expect(onOpen).toHaveBeenCalledWith("s1");
    expect(onSelect).not.toHaveBeenCalled();

    await act(async () => document.querySelector<HTMLElement>('[data-testid="coverage-match-row-s1"]')!.click());
    expect(onSelect).toHaveBeenCalledWith("s1");
  });
});
