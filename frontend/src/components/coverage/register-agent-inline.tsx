"use client";

// O8-b: "I already use this" - the company names the agent it runs for
// this step and it lands in the (otherwise headless) agent registry, which
// is what turns "an agent type could do this" into "we automated it".
// Shown in the step panel and in the AI roles guide.
//
// HRP-1199: the agents named before are offered first, so the next step
// does not ask for the same name again - a second agent with the same name
// would be refused (the registry keeps names unique) and would split one
// tool in two.
//
// HRP-1182 (QA 20.11): a link, so it reads as something to click, and what it
// opens is a window over the page, not a form pushing the row apart.
//
// HRP-1291 / HRP-1325: naming a bot here is the company's word for these
// steps (`stepIds` - the panel's one step, or the steps of a role in the AI
// roles guide that have no bot yet): the bot, new or named before, is put on
// each of them (`manual_agent_id`), and stands on no other step. A bot of
// another role comes with its role (`manual_pack_id`) - a bot stands by the
// step's role - and that leaves a ready instruction written for another
// role: the window says so and asks first.
//
// For several steps it is a series of step edits (`bot-series.tsx`), and the
// window is plain about it: how many steps before it starts, how many of them
// it got through if it stops, and that the bot itself is registered either
// way. The guide names every step of the role; the panel names its own step,
// and HRP-1407: where the process has more steps of the bot's role without a
// bot, asks whether it goes on them too - before a new name is registered, so
// closing the question costs nothing and gives the form back.

import { type ComponentProps, useEffect, useRef, useState } from "react";
import { useTranslations } from "next-intl";
import { toast } from "sonner";

import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import {
  BotSeriesAsk,
  botsOf,
  otherSteps,
  panelEdits,
  QuestionTitle,
  readAgain,
  secondPress,
  type StoredBots,
  storedBots,
  useBotSeries,
} from "@/components/coverage/bot-series";
import { useProcess } from "@/components/coverage/process-context";
import { usePackLabel } from "@/components/coverage/step-meta";
import { useCostConfirmation } from "@/hooks/use-cost-confirmation";
import { useUnsavedChangesGuard } from "@/hooks/use-unsaved-changes-guard";
import { type CoverageStep, type RegisteredAgent, type WorkStep, workApi } from "@/lib/api/work";

interface RegisterAgentProps {
  packId: string;
  /** The steps the bot is named for. */
  stepIds: string[];
  /** Of `stepIds`, the steps whose instruction is ready: a bot of another
   * role changes their role, and the instruction is then another role's. */
  readyStepIds?: string[];
  /** The process of the steps. With it they are read when the window opens
   * and again when the bot is named, and one another editor gave a bot is
   * left alone - for a series; the panel's one step is the editor's own word. */
  containerId?: string;
  /** HRP-1407, the panel's window, `stepIds` its one step: that step's row,
   * every row of the process, and its steps as the page has them stored. With
   * it the window asks about the other steps of the bot's role. */
  process?: { row: CoverageStep; steps: CoverageStep[]; stored: WorkStep[] };
  /** HRP-863: the company named this pack on the step, so only the bots of
   * that pack are offered. */
  packManual?: boolean;
  /** Prefix: the window is `${testId}-dialog`, its input `${testId}-input`,
   * the submit `${testId}-save`, a known agent `${testId}-agent-${id}`,
   * the series note `${testId}-series`, the role change `${testId}-role-change`
   * with `${testId}-role-change-confirm`. */
  testId: string;
  /** The window is done or stopped with no step saved: a bot may be registered
   * all the same, and the page reads it again. A step that was saved tells the
   * page itself (`useSaveSteps`) - one reading either way. */
  onRegistered: () => void;
}

/** HRP-1378: a long label takes several lines, not a scroll sideways. */
const WRAP = "h-auto max-w-full whitespace-normal text-left";

/** "I have a bot for this". */
export function UseBotLink({ testId, onClick }: { testId: string; onClick: () => void }) {
  const t = useTranslations("coverage");
  return (
    <Button size="sm" variant="link" className="h-auto p-0 underline" onClick={onClick} data-testid={testId}>
      {t("botUse")}
    </Button>
  );
}

/** The link and its window. */
export function RegisterAgentInline(props: RegisterAgentProps) {
  const [open, setOpen] = useState(false);
  return (
    <>
      <UseBotLink testId={props.testId} onClick={() => setOpen(true)} />
      {open && <RegisterAgentDialog {...props} onClose={() => setOpen(false)} />}
    </>
  );
}

type Bot = Pick<RegisteredAgent, "id" | "name" | "pack_id" | "pack_code">;
/** The bot to put: one named before, or a name to register (no id). */
type NamedBot = Pick<RegisteredAgent, "name" | "pack_id"> & { id?: string };

/** The window of "I have a bot for this", mounted while it is open - also
 * opened by "Add another bot…" in the step bot's menu (HRP-1291). */
export function RegisterAgentDialog({
  packId,
  packManual = false,
  stepIds,
  readyStepIds = [],
  containerId,
  process,
  testId,
  onRegistered,
  openedFrom,
  onClose,
}: RegisterAgentProps & {
  /** The control the keyboard goes back to, where the one pressed goes away
   * with its menu. By default the one that had it when the window opened. */
  openedFrom?: ComponentProps<typeof DialogContent>["finalFocus"];
  onClose: () => void;
}) {
  const t = useTranslations("coverage");
  const packLabel = usePackLabel();
  const { cost } = useCostConfirmation("work_step.update");
  const newBot = useCostConfirmation("ai_agent.create").cost;
  const [name, setName] = useState("");
  const [saving, setSaving] = useState(false);
  // Not while a change of one of the steps is under way (HRP-1417): the series
  // would be checked against the steps from before it.
  const { held } = useProcess().changes;
  const busy = saving || stepIds.some((id) => held.has(id));
  useUnsavedChangesGuard(name.trim() !== "");
  const putSeries = useBotSeries();
  // Every active bot of the registry: a name typed in is looked up here.
  const [known, setKnown] = useState<RegisteredAgent[]>([]);
  // The active AI roles the company sees; null while that list is unknown.
  const [live, setLive] = useState<Set<string> | null>(null);
  // A bot stands on a step only by an active AI role, as "Fits" offers it:
  // one without a role, or of a role switched off, would be refused. With no
  // list of roles the step's PATCH says so itself.
  // The bots of the steps' role come first.
  const agents = known
    .filter((a) => a.pack_id && (!live || live.has(a.pack_id)) && (!packManual || a.pack_id === packId))
    .sort((a, b) => Number(b.pack_id === packId) - Number(a.pack_id === packId));
  // A bot of another role waiting for the editor's yes.
  const [roleChange, setRoleChange] = useState<Bot | null>(null);
  // HRP-1407: a bot waiting for "on the role's other steps too?".
  const [ask, setAsk] = useState<{ bot: NamedBot; packCode: string | null } | null>(null);
  const othersOf = (bot: NamedBot) =>
    process ? otherSteps(process.steps, bot.pack_id, process.row.step_id) : [];
  // The window takes the keyboard to the name itself (`initialFocus`): with
  // `autoFocus` it had it before the window knew where to give it back. A
  // question that gave the form back leaves it to the form.
  const field = useRef<HTMLInputElement>(null);
  const asking = !!ask || !!roleChange;
  const asked = useRef(false);
  useEffect(() => {
    if (!asking && asked.current) field.current?.focus();
    asked.current = asking;
  }, [asking]);
  const ready = stepIds.filter((id) => readyStepIds.includes(id)).length;
  const roleOf = (bot: Bot) => packLabel(bot.pack_code);
  // The series' steps as they were when the window opened; null - unread.
  // The panel's page has them (`process.stored`).
  const opened = useRef<Promise<StoredBots | null>>(Promise.resolve(null));
  const inPanel = !!process;
  useEffect(() => {
    if (containerId && !inPanel) opened.current = storedBots(containerId).catch(() => null);
  }, [containerId, inPanel]);

  // Asked on every open; an answer that lands after Cancel, a reopen or
  // the row going away is dropped.
  useEffect(() => {
    let cancelled = false;
    // No list of bots (no right to read the registry, a network blip): the
    // field for a new name is still there.
    Promise.allSettled([workApi.listAgents(), workApi.listPacks()])
      .then(([bots, packs]) => {
        const items = bots.status === "fulfilled" ? [...bots.value.items] : [];
        const roles = packs.status === "fulfilled" ? new Set(packs.value.map((pack) => pack.id)) : null;
        if (cancelled) return;
        setKnown(items);
        setLive(roles);
      })
      // An answer of another shape: as no answer.
      .catch(() => {
        if (cancelled) return;
        setKnown([]);
        setLive(null);
      });
    return () => {
      cancelled = true;
    };
  }, []);

  /** Registers the name if it is a new one, then puts the bot on the steps. */
  async function run(named: NamedBot, others: CoverageStep[] = []) {
    setSaving(true);
    let wrote = false;
    let error: string | null;
    let text: string | null = null;
    try {
      // Before a new name is registered, and paid for. The panel's step alone
      // is the editor's own word: nothing to read.
      const now = containerId && (!process || others.length > 0) ? await readAgain(containerId) : null;
      const bot = { ...named, id: named.id ?? (await register(named.name)) };
      const role = bot.pack_id === packId ? {} : { manual_pack_id: bot.pack_id };
      ({ wrote, error, text } = await putSeries({
        bot: bot.id,
        edits: process
          ? panelEdits(process.row, bot, others.map((s) => s.step_id))
          : stepIds.map((stepId) => ({ stepId, patch: { manual_agent_id: bot.id, ...role } })),
        // The role the other steps are of: the bot's in the panel, the
        // steps' own in the guide.
        packId: process ? bot.pack_id : packId,
        now,
        before: process ? botsOf(process.stored) : await opened.current,
      }));
    } catch (err) {
      error = err instanceof Error ? err.message : t("saveFailed");
    }
    setSaving(false);
    if (error) {
      toast.error(error);
      // The window stays, back on the form: a bot registered with its steps
      // left unsaved is among the known ones, to be pressed again for the rest.
      setAsk(null);
    } else {
      toast.success(text ?? t(named.id ? "botLinked" : "botRegistered"));
      onClose();
    }
    if (!wrote) onRegistered();
  }

  async function register(name: string): Promise<string> {
    const { id } = await workApi.registerAgent({ name, pack_id: packId });
    // Known from now on: a retry after a failed save puts this bot on the
    // step instead of registering the name again (409).
    setKnown((prev) => [
      ...prev,
      { id, name, pack_id: packId, pack_code: null, primitive_overrides: [], effective_primitive_codes: [] },
    ]);
    return id;
  }

  /** The bot is settled: asks about the role's other steps, if there are any. */
  function proceed(bot: NamedBot) {
    const others = othersOf(bot);
    if (others.length === 0) return void run(bot);
    setRoleChange(null);
    setAsk({ bot, packCode: others[0].agent?.pack_code ?? null });
  }

  /** A bot named before: a bot of another role asks first (HRP-1331, QA
   * 18.12) - it changes the role. */
  function pick(bot: Bot) {
    if (bot.pack_id !== packId) setRoleChange(bot);
    else proceed(bot);
  }

  function submit(e: React.FormEvent) {
    e.preventDefault();
    const trimmed = name.trim();
    if (!trimmed) return;
    // Every bot of the registry the window may put here, not only the ones
    // offered: a name taken by a bot of a role switched off goes to the step,
    // which says why not, instead of a second registration the registry
    // refuses. A bot with no role, or of another role where the company
    // named the step's (HRP-863), is not one of them: its name goes to the
    // registry, which says it is taken, and the step stays as it is.
    const named = known.find(
      (a) =>
        a.name.toLowerCase() === trimmed.toLowerCase() && a.pack_id && (!packManual || a.pack_id === packId),
    );
    if (named) return pick(named);
    proceed({ name: trimmed, pack_id: packId });
  }

  /** Esc, the cross, a click outside: the question gives the form back, with
   * the name typed. While the bot is being put the window stays. */
  function dismiss() {
    if (saving) return;
    if (ask) setAsk(null);
    else onClose();
  }

  return (
    <Dialog open onOpenChange={(next) => !next && dismiss()}>
      <DialogContent className="sm:max-w-md [overflow-wrap:anywhere]" initialFocus={field} finalFocus={openedFrom} data-testid={`${testId}-dialog`}>
        {!ask && (
          <DialogHeader>
            {roleChange ? (
              <QuestionTitle busy={saving}>{t("botRoleChangeTitle", { role: roleOf(roleChange) })}</QuestionTitle>
            ) : (
              <DialogTitle>{t("botUseTitle")}</DialogTitle>
            )}
          </DialogHeader>
        )}
        {ask && process ? (
          <BotSeriesAsk
            packCode={ask.packCode}
            others={othersOf(ask.bot)}
            row={process.row}
            saving={saving}
            onAnswer={(all) => void run(ask.bot, all ? othersOf(ask.bot) : [])}
          />
        ) : roleChange ? (
          <div className="grid gap-4" data-testid={`${testId}-role-change`}>
            <p className="text-sm text-muted-foreground">
              {t("botRoleChangeText", {
                name: roleChange.name,
                role: roleOf(roleChange),
                count: stepIds.length,
              })}
              {/* Only where an instruction is ready: it was written for the
                  role that goes. */}
              {ready > 0 && ` ${t("botRoleChangeReady", { ready })}`}
            </p>
            <DialogFooter>
              <Button type="button" variant="outline" disabled={saving} onClick={() => setRoleChange(null)}>
                {t("cancel")}
              </Button>
              <Button
                type="button"
                disabled={busy}
                className={`min-h-8 py-1 ${WRAP}`}
                onClick={(e) => !secondPress(e) && proceed(roleChange)}
                data-testid={`${testId}-role-change-confirm`}
              >
                {t("botRoleChangeConfirm")}
              </Button>
            </DialogFooter>
          </div>
        ) : (
          <>
            {stepIds.length > 1 && (
              <p className="text-sm text-muted-foreground" data-testid={`${testId}-series`}>
                {t("botSeriesNote", { count: stepIds.length })}
                {cost !== null && ` ${t("costNote", { cost: cost * stepIds.length })}`}
                {newBot !== null && ` ${t("costNewBot", { cost: newBot })}`}
              </p>
            )}
            {agents.length > 0 && (
              <div className="flex min-w-0 flex-wrap items-center gap-2" data-testid={`${testId}-known`}>
                <span className="text-sm text-muted-foreground">{t("botPickExisting")}</span>
                {agents.map((agent) => (
                  <Button
                    key={agent.id}
                    type="button"
                    size="sm"
                    variant="outline"
                    className={`min-h-7 py-1 ${WRAP}`}
                    disabled={busy}
                    onClick={() => pick(agent)}
                    data-testid={`${testId}-agent-${agent.id}`}
                  >
                    {/* The role only where it is another one, and known. */}
                    {agent.pack_id === packId || !roleOf(agent)
                      ? agent.name
                      : t("botOfRole", { name: agent.name, role: roleOf(agent) })}
                  </Button>
                ))}
              </div>
            )}
            <form onSubmit={submit} className="grid gap-4">
              <Input
                value={name}
                onChange={(e) => setName(e.target.value)}
                placeholder={t("botNamePlaceholder")}
                maxLength={200}
                disabled={saving}
                ref={field}
                data-testid={`${testId}-input`}
              />
              <DialogFooter>
                <Button type="button" variant="outline" disabled={saving} onClick={onClose}>
                  {t("cancel")}
                </Button>
                <Button type="submit" disabled={busy || !name.trim()} data-testid={`${testId}-save`}>
                  {t("botConnect")}
                </Button>
              </DialogFooter>
            </form>
          </>
        )}
      </DialogContent>
    </Dialog>
  );
}
