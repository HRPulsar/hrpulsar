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
// For several steps (the guide) it is a series of step edits, one PATCH
// each, and the window is plain about it: how many steps before it starts,
// how many of them it got through if it stops, and that the bot itself is
// registered either way. The steps are read again at the press, and a step
// with a working bot - a bot of the step's role; any bot while the registry
// is not read to the end - is left alone. A bot that does not stand there
// (switched off, of another role) is replaced if it was there when the
// window opened, and left alone if another editor put it there since.
// Pressing again after a stop goes only to the steps still without the bot;
// a step this window filled is the editor's own.

import { useEffect, useRef, useState } from "react";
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
import { usePackLabel } from "@/components/coverage/step-meta";
import { useCostConfirmation } from "@/hooks/use-cost-confirmation";
import { type RegisteredAgent, workApi } from "@/lib/api/work";

/** What one step edit costs a workspace with billing (`work_step.update`). */
const STEP_EDIT_ACTION = "work_step.update";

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
  /** HRP-863: the company named this pack on the step, so only the bots of
   * that pack are offered. */
  packManual?: boolean;
  /** Prefix: the window is `${testId}-dialog`, its input `${testId}-input`,
   * the submit `${testId}-save`, a known agent `${testId}-agent-${id}`,
   * the series note `${testId}-series`, the role change `${testId}-role-change`
   * with `${testId}-role-change-confirm`. */
  testId: string;
  onRegistered: () => void;
}

export function RegisterAgentInline(props: RegisterAgentProps) {
  const t = useTranslations("coverage");
  const [open, setOpen] = useState(false);
  return (
    <>
      <Button
        size="sm"
        variant="link"
        className="h-auto p-0 underline"
        onClick={() => setOpen(true)}
        data-testid={props.testId}
      >
        {t("botUse")}
      </Button>
      {open && <RegisterAgentDialog {...props} onClose={() => setOpen(false)} />}
    </>
  );
}

/** A series that stopped part-way: how far it got, and the step's answer. */
class SeriesStopped extends Error {
  constructor(
    readonly done: number,
    readonly total: number,
    reason: string,
  ) {
    super(reason);
  }
}

type Bot = Pick<RegisteredAgent, "id" | "name" | "pack_id" | "pack_code">;

/** Each step's bot (`manual_agent_id`) as the process stores it now. */
async function storedBots(containerId: string): Promise<Map<string, string | null>> {
  return new Map((await workApi.listSteps(containerId)).map((step) => [step.id, step.manual_agent_id ?? null]));
}

/** The window of "I have a bot for this", mounted while it is open - also
 * opened by "Add another bot…" in the step bot's menu (HRP-1291). */
export function RegisterAgentDialog({
  packId,
  packManual = false,
  stepIds,
  readyStepIds = [],
  containerId,
  testId,
  onRegistered,
  onClose,
}: RegisterAgentProps & { onClose: () => void }) {
  const t = useTranslations("coverage");
  const packLabel = usePackLabel();
  const { cost } = useCostConfirmation(STEP_EDIT_ACTION);
  const [name, setName] = useState("");
  const [saving, setSaving] = useState(false);
  // Every active bot of the registry: a name typed in is looked up here, and
  // a working bot found on a step at the press is one of them.
  const [known, setKnown] = useState<RegisteredAgent[]>([]);
  // The registry read to the end: its answer came and was not cut at the
  // page size. Without it a bot on a step cannot be told working or not.
  const [whole, setWhole] = useState(false);
  // The active AI roles the company sees; null while that list is unknown.
  const [live, setLive] = useState<Set<string> | null>(null);
  // A bot stands on a step only by an active AI role, as "Fits" offers it:
  // one without a role, or of a role switched off, would be refused. With no
  // list of roles the step's PATCH says so itself.
  const agents = known.filter(
    (a) => a.pack_id && (!live || live.has(a.pack_id)) && (!packManual || a.pack_id === packId),
  );
  // A bot of another role waiting for the editor's yes.
  const [roleChange, setRoleChange] = useState<Bot | null>(null);
  const ready = stepIds.filter((id) => readyStepIds.includes(id)).length;
  const roleOf = (bot: Bot) => packLabel(bot.pack_code ?? null);
  // The series' steps as they were when the window opened; null - unread.
  const opened = useRef<Promise<Map<string, string | null> | null>>(Promise.resolve(null));
  // The steps this window put a bot on, and the bot.
  const filled = useRef(new Map<string, string>());
  useEffect(() => {
    if (containerId) opened.current = storedBots(containerId).catch(() => null);
  }, [containerId]);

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
        setWhole(bots.status === "fulfilled" && items.length >= bots.value.total);
        setLive(roles);
      })
      // An answer of another shape: as no answer.
      .catch(() => {
        if (cancelled) return;
        setKnown([]);
        setWhole(false);
        setLive(null);
      });
    return () => {
      cancelled = true;
    };
  }, []);

  async function run(action: () => Promise<string>) {
    setSaving(true);
    try {
      toast.success(await action());
      onClose();
      onRegistered();
    } catch (err) {
      toast.error(
        err instanceof SeriesStopped && err.total > 1
          ? t("botSeriesStopped", { done: err.done, total: err.total, reason: err.message })
          : err instanceof Error
            ? err.message
            : t("saveFailed"),
      );
      // A bot may be registered with only its steps left unsaved: the page
      // learns of it (the step bot's menu lists it), the window stays - the
      // bot is among the known ones, to be pressed again for the rest.
      onRegistered();
    } finally {
      setSaving(false);
    }
  }

  // ponytail: one PATCH per step, in turn - a role has a handful of steps
  // in a process; a bulk call if the guide ever names a bot for dozens.
  async function bind(bot: Bot, registered = false): Promise<string> {
    const role = bot.pack_id === packId ? {} : { manual_pack_id: bot.pack_id };
    let targets = stepIds;
    let done = 0;
    let taken = 0;
    if (containerId) {
      // The steps as they are now, not as the screen drew them a while ago.
      const before = await opened.current;
      const now = await storedBots(containerId);
      // A bot of the step's role stands there; with the registry not read to
      // the end, any bot might.
      const works = (agentId: string) => !whole || known.some((a) => a.id === agentId && a.pack_id === packId);
      targets = [];
      for (const id of stepIds) {
        if (!now.has(id)) continue;
        const stored = now.get(id) ?? null;
        // Already there: a run that stopped before, pressed again.
        if (stored === bot.id) done += 1;
        // This window's own bot from a press before: the editor's word, and
        // the bot picked now replaces it.
        else if (!stored || filled.current.get(id) === stored) targets.push(id);
        // A working bot, or one another editor put there since the window
        // opened: theirs to keep. Unread at the open, any bot there is theirs.
        else if (works(stored) || stored !== (before ? (before.get(id) ?? null) : null)) taken += 1;
        else targets.push(id);
      }
    }
    const total = done + targets.length;
    for (const id of targets) {
      try {
        await workApi.updateStep(id, { manual_agent_id: bot.id, ...role });
        filled.current.set(id, bot.id);
      } catch (err) {
        throw new SeriesStopped(done, total, err instanceof Error ? err.message : t("saveFailed"));
      }
      done += 1;
    }
    if (stepIds.length === 1 && taken === 0) return t(registered ? "botRegistered" : "botLinked");
    return [t("botSeriesDone", { count: done }), taken > 0 && t("botSeriesTaken", { count: taken })]
      .filter(Boolean)
      .join(" ");
  }

  /** A bot named before: put at once when it is of the steps' role; a bot of
   * another role asks first (HRP-1331, QA 18.12) - it changes the role. */
  function pick(bot: Bot) {
    if (bot.pack_id !== packId) setRoleChange(bot);
    else void run(() => bind(bot));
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
    void run(async () => {
      const { id } = await workApi.registerAgent({ name: trimmed, pack_id: packId });
      // Known from now on: a retry after a failed save below puts this bot
      // on the step instead of registering the name again (409).
      const added: RegisteredAgent = { id, name: trimmed, pack_id: packId, primitive_overrides: [], effective_primitive_codes: [] };
      setKnown((prev) => [...prev, added]);
      return bind(added, true);
    });
  }

  return (
    <Dialog open onOpenChange={(next) => !next && onClose()}>
      <DialogContent className="sm:max-w-md" data-testid={`${testId}-dialog`}>
        <DialogHeader>
          <DialogTitle>
            {roleChange ? t("botRoleChangeTitle", { role: roleOf(roleChange) }) : t("botUseTitle")}
          </DialogTitle>
        </DialogHeader>
        {roleChange ? (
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
                disabled={saving}
                onClick={() => void run(() => bind(roleChange))}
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
              </p>
            )}
            {agents.length > 0 && (
              <div className="flex flex-wrap items-center gap-2" data-testid={`${testId}-known`}>
                <span className="text-sm text-muted-foreground">{t("botPickExisting")}</span>
                {agents.map((agent) => (
                  <Button
                    key={agent.id}
                    type="button"
                    size="sm"
                    variant="outline"
                    disabled={saving}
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
                autoFocus
                data-testid={`${testId}-input`}
              />
              <DialogFooter>
                <Button type="button" variant="outline" onClick={onClose}>
                  {t("cancel")}
                </Button>
                <Button type="submit" disabled={saving || !name.trim()} data-testid={`${testId}-save`}>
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
