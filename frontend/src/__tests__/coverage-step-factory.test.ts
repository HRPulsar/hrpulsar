// HRP-1396: the step factory of the Coverage tests asks for the backend's
// words. A step's lane and whether AI does it are worked out on the backend
// and read on the screen; the factory works nothing out, so a fixture that
// sets a mode, a scope or a verdict and leaves the word that goes with it at
// the default would contradict itself unseen.

import { describe, expect, it } from "vitest";

import { makeStep, realStep } from "./coverage-step-factory";

describe("makeStep", () => {
  it("refuses a verdict, or a mode, with no ai_step said", () => {
    expect(() => makeStep({ verdict: "human" })).toThrow("says its ai_step too");
    expect(() => makeStep({ mode: "blocked_judgment", lane: "people", hours_lane: "people" })).toThrow("says its ai_step too");
    expect(makeStep({ verdict: "human", ai_step: false }).ai_step).toBe(false);
  });

  it("refuses a mode, or a scope, with no lane said", () => {
    expect(() => makeStep({ mode: "automatable", ai_step: true })).toThrow("says its lane and hours_lane too");
    expect(() => makeStep({ in_scope: false, hours_lane: "people" })).toThrow("says its lane too");
    expect(() => makeStep({ mode: "blocked_judgment" })).toThrow("says its lane and hours_lane and ai_step too");
    expect(makeStep({ mode: "automatable", lane: "ai", hours_lane: "ai", ai_step: true }).lane).toBe("ai");
  });

  it("refuses a lane, or an AI role taken off, with no lane of the hours said (HRP-1416)", () => {
    expect(() => makeStep({ mode: "automatable", lane: "ai", ai_step: true })).toThrow("says its hours_lane too");
    expect(() => makeStep({ agent: null })).toThrow("says its hours_lane too");
    expect(makeStep({ agent: null, hours_lane: "people" })).toMatchObject({ lane: "review", hours_lane: "people" });
  });

  it("refuses a mode set by hand with no word on its role (HRP-1417)", () => {
    expect(() => makeStep({ mode_manual: true })).toThrow("says its awaits_role too");
    expect(makeStep({ mode_manual: true, awaits_role: true }).awaits_role).toBe(true);
  });

  it("holds each layer to it: a helper's word does not stand in for the one a test left out", () => {
    const base = { mode: "automatable", lane: "ai", hours_lane: "ai", ai_step: true } as const;
    expect(() => makeStep(base, { verdict: "gap" })).toThrow("says its ai_step too");
    expect(() => makeStep(base, { mode: "blocked_judgment", ai_step: false })).toThrow("says its lane and hours_lane too");
    expect(makeStep(base, { verdict: "gap", ai_step: false })).toMatchObject({ lane: "ai", ai_step: false });
    // Nothing of these set: nothing asked.
    expect(makeStep(base, { title: "Sort the requests" }).ai_step).toBe(true);
    expect(makeStep().lane).toBe("review");
  });
});

describe("realStep", () => {
  it("takes a row the backend computed, and says which one is not there", () => {
    expect(realStep("ai/role/no-bot/no-code/free").lane).toBe("ai");
    expect(realStep("ai/role/no-bot/no-code/free", "demo").open_items).toEqual(["instructions"]);
    expect(() => realStep("no/such/state")).toThrow('has no row "no/such/state | company"');
  });
});
