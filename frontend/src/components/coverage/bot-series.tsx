"use client";

// HRP-1325 / HRP-1407: one bot put on several steps of a process, as a series
// of step edits. Three places run it: the AI roles guide (every step of a role
// that has no bot), and in the step panel "I have a bot for this" and "Put on
// this step" - the panel's step and, once the editor says so, the process's
// other steps of the bot's role (`BotSeriesAsk`).
//
// The process is read again at the press. The panel's own step is the editor's
// word: always put, and first, so nothing else is touched when it fails. Any
// other step is put on only while it is still one of the role's without a bot,
// as it was when offered (`wantsBot`); one that got a bot, a person,
// code or another role since is left alone and named at the end. A bot stored on
// a step that does not stand there (switched off, of another role) is replaced
// if it was there before, and left alone if another editor put it there since.
// A series that stopped is pressed again for the steps still without the bot;
// a step it filled is the editor's own, and counts.

import { type MouseEvent, type ReactNode, type RefObject, useEffect, useRef } from "react";
import { useTranslations } from "next-intl";

import { Button } from "@/components/ui/button";
import { DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { useProcess, useSaveSteps } from "@/components/coverage/process-context";
import { roleStep, wantsBot } from "@/components/coverage/process-lanes";
import { usePackLabel } from "@/components/coverage/step-meta";
import { type CoverageStep, type StepPatch, workApi } from "@/lib/api/work";

/** Each step's bot (`manual_agent_id`) as the process stores it. */
export type StoredBots = Map<string, string | null>;

export function botsOf(steps: { id: string; manual_agent_id: string | null }[]): StoredBots {
  return new Map(steps.map((step) => [step.id, step.manual_agent_id]));
}

export async function storedBots(containerId: string): Promise<StoredBots> {
  return botsOf(await workApi.listSteps(containerId));
}

/** The process at the press: the bot each step stores, and its row. */
interface ProcessNow {
  bots: StoredBots;
  rows: Map<string, CoverageStep>;
}

/** Reads it, before anything is paid for: a new bot is registered after. */
export async function readAgain(containerId: string): Promise<ProcessNow> {
  const [bots, coverage] = await Promise.all([storedBots(containerId), workApi.getCoverage(containerId)]);
  return { bots, rows: new Map(coverage.steps.map((row) => [row.step_id, row])) };
}

/** The process's other steps a bot of the role `packId` is offered to - the
 * ones the question is about. */
export function otherSteps(steps: CoverageStep[], packId: string | null, stepId: string): CoverageStep[] {
  return steps.filter((s) => s.step_id !== stepId && wantsBot(s, packId));
}

export interface BotEdit {
  stepId: string;
  patch: StepPatch;
  /** The panel's step: put whatever stands there. */
  own?: boolean;
  /** The bot stands on it by the page's row: no edit is due. */
  stands?: boolean;
}

/** What puts a bot on the panel's step, and on `others` of the bot's role. A
 * bot of another role comes with its role - a bot stands by the step's role. */
export function panelEdits(
  row: CoverageStep,
  bot: { id: string; pack_id: string | null },
  others: string[],
): BotEdit[] {
  return [
    {
      stepId: row.step_id,
      own: true,
      stands: row.agent?.agent_id === bot.id,
      patch: {
        manual_agent_id: bot.id,
        ...(bot.pack_id === row.agent?.pack_id ? {} : { manual_pack_id: bot.pack_id }),
        // HRP-1324: a step marked as code's that shows as an AI step (no
        // role took it) is a model's once a bot is put on it. The
        // code's name goes with the mark: it would show in place of a code bot's.
        ...(row.by_code ? { by_code: false, code_name: null } : {}),
      },
    },
    ...others.map((stepId) => ({ stepId, patch: { manual_agent_id: bot.id } })),
  ];
}

interface Series {
  bot: string;
  edits: BotEdit[];
  /** The role the steps that are not `own` are offered the bot by. */
  packId: string | null;
  /** The process as it is now (`readAgain`). Null for the panel's step alone:
   * its edit is sent. */
  now: ProcessNow | null;
  /** The bots as the editor's screen knew them; null - unknown, and any bot
   * on a step is then another editor's. */
  before: StoredBots | null;
}

interface SeriesResult {
  /** A step was saved: the page has heard of it (`useSaveSteps`). */
  wrote: boolean;
  /** What to say of a failure. */
  error: string | null;
  /** What to say of a series that went through; null when it was one step. */
  text: string | null;
}

/** Puts the bot on the steps, one PATCH each. The caller shows the result. A
 * step gone in the meantime is skipped. */
export function useBotSeries(): (series: Series) => Promise<SeriesResult> {
  const t = useTranslations("coverage");
  const saveSteps = useSaveSteps();
  // The steps put here so far, and the bot.
  const filled = useRef(new Map<string, string>());
  // The steps left alone so far, and why: the page read again, they are no
  // longer among the steps asked for, and are named with the rest all the same.
  const left = useRef(new Map<string, { bot: string; why: "taken" | "changed" }>());
  // ponytail: one PATCH per step, in turn - a role has a handful of steps
  // in a process; a bulk call if a bot is ever named for dozens.
  return async ({ bot, edits, packId, now, before }) => {
    // Put here by a run that stopped, and no longer among the steps asked for.
    const asked = new Set(edits.map((edit) => edit.stepId));
    let done = [...filled.current].filter(
      ([id, put]) => put === bot && !asked.has(id) && (!now || now.bots.get(id) === bot),
    ).length;
    const targets: BotEdit[] = [];
    for (const edit of edits) {
      const { stepId: id, own } = edit;
      const ours = filled.current.get(id);
      const row = now?.rows.get(id);
      const stored = now?.bots.get(id) ?? null;
      const standing = row?.agent?.agent_id ?? null;
      left.current.delete(id);
      if (own || !now) {
        // The bot is there already, by the freshest word: nothing to pay for.
        const there = now ? stored === bot && (standing === bot || ours === bot) : edit.stands || ours === bot;
        if (there) done += 1;
        else targets.push(edit);
        continue;
      }
      if (!row || !now.bots.has(id)) continue;
      // Already there: a run that stopped before, pressed again. Asked first:
      // a code bot's step is code's from then on.
      if (row.ai_step && stored === bot && standing === bot) done += 1;
      // A person, code or nobody does it now, whatever bot it stores.
      else if (!roleStep(row)) left.current.set(id, { bot, why: "changed" });
      else if (row.agent?.pack_id !== packId) left.current.set(id, { bot, why: "changed" });
      else if (stored && stored === ours) targets.push(edit);
      else if (standing || (stored && stored !== (before?.get(id) ?? null))) left.current.set(id, { bot, why: "taken" });
      else targets.push(edit);
    }
    const total = done + targets.length;
    const count = (why: "taken" | "changed") => [...left.current.values()].filter((s) => s.bot === bot && s.why === why).length;
    const taken = count("taken");
    const changed = count("changed");
    const skipped = [
      taken > 0 && t("botSeriesTaken", { count: taken }),
      changed > 0 && t("botSeriesChanged", { count: changed }),
    ];
    const say = (...text: (string | false)[]) => text.filter(Boolean).join(" ");
    const { saved, error } = await saveSteps(targets.map(({ stepId, patch }) => ({ stepId, patch })));
    // In turn, stopped by the first failure: the saved ones are the first.
    for (const { stepId } of targets.slice(0, saved.length)) filled.current.set(stepId, bot);
    done += saved.length;
    const wrote = saved.length > 0;
    if (error) {
      const reason = error.message;
      // The reason stays last: it may come without a full stop.
      const stopped = total > 1 ? t("botSeriesStopped", { done, total, reason }) : reason;
      return { wrote, error: say(...skipped, stopped), text: null };
    }
    if (total === 1 && edits.length === 1 && taken + changed === 0) return { wrote, error: null, text: null };
    return { wrote, error: null, text: say(t("botSeriesDone", { count: done }), ...skipped) };
  };
}

/** The title of a question, and where the keyboard goes: when the question
 * takes the place of a window's form (the button pressed went with the form),
 * and when it is open again after an answer that failed (`busy`).
 * `opened` - the question is what the window opens with: the window takes the
 * keyboard there itself (`initialFocus`). Taken earlier, the window would not
 * know what had it before, and would give it back to nothing on closing. */
export function QuestionTitle({
  busy = false,
  opened,
  children,
}: {
  busy?: boolean;
  opened?: RefObject<HTMLHeadingElement | null>;
  children: ReactNode;
}) {
  const own = useRef<HTMLHeadingElement>(null);
  const title = opened ?? own;
  useEffect(() => own.current?.focus(), []);
  const waited = useRef(false);
  useEffect(() => {
    if (waited.current && !busy) title.current?.focus();
    waited.current = busy;
  }, [busy, title]);
  return (
    <DialogTitle ref={title} tabIndex={-1} className="outline-none">
      {children}
    </DialogTitle>
  );
}

/** A question takes the place of the form under the pointer: the second press
 * of a double click lands on its button, and is not an answer. */
export const secondPress = (event: MouseEvent) => event.detail > 1;

/** HRP-1407: "put the bot on the role's other steps too?" - the inside of a
 * window, asked before anything is done: closing it changes nothing. */
export function BotSeriesAsk({
  packCode,
  others,
  row,
  saving,
  title,
  onAnswer,
}: {
  /** The bot's role. */
  packCode: string | null;
  /** The steps it asks about, as the page shows them now (`otherSteps`):
   * what is counted is what "all" sends. */
  others: CoverageStep[];
  row: CoverageStep;
  /** An answer is being carried out. */
  saving: boolean;
  /** Given by a window that opens with this question (`QuestionTitle`). */
  title?: RefObject<HTMLHeadingElement | null>;
  onAnswer: (all: boolean) => void;
}) {
  const t = useTranslations("coverage");
  const packLabel = usePackLabel();
  const count = others.length;
  // A change of any of these steps is under way, or their rows are not read
  // again after one: the count is from before it (HRP-1417).
  const { held } = useProcess().changes;
  const busy = saving || [row, ...others].some((s) => held.has(s.step_id));
  return (
    <div className="grid gap-4 [overflow-wrap:anywhere]" data-testid="coverage-bot-series-ask">
      <DialogHeader>
        <QuestionTitle busy={busy} opened={title}>{t("botSeriesAskTitle")}</QuestionTitle>
        <DialogDescription>{t("botSeriesAskText", { role: packLabel(packCode), count })}</DialogDescription>
      </DialogHeader>
      <DialogFooter>
        <Button
          type="button"
          variant="outline"
          disabled={busy}
          onClick={(e) => !secondPress(e) && onAnswer(false)}
          data-testid="coverage-bot-series-one"
        >
          {t("botSeriesAskOne")}
        </Button>
        <Button
          type="button"
          // The page read again, and none of them waits for a bot any more.
          disabled={busy || count === 0}
          onClick={(e) => !secondPress(e) && onAnswer(true)}
          data-testid="coverage-bot-series-all"
        >
          {t("botSeriesAskAll")}
        </Button>
      </DialogFooter>
    </div>
  );
}
