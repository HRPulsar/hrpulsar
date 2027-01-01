"use client";

// HRP-1280: everything about one step, opened from the map or the table -
// who does it, who checks or answers for it (a suggestion from the team's
// assessments, confirmed in one click), the bot and its instruction, who
// can step in if the bot is down, the time, why the split is what it is,
// and the hand override. The mode and the AI quality live here, not on the
// rows.

import { type ComponentProps, type FocusEvent, type RefObject, useCallback, useEffect, useId, useRef, useState } from "react";
import { useLocale, useTranslations } from "next-intl";
import { ChevronRight, FileText, X } from "lucide-react";
import { toast } from "sonner";

import { Button } from "@/components/ui/button";
import { Dialog, DialogContent } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import type { AssigneeField } from "@/components/coverage/assign-person-dialog";
import { BotSeriesAsk, botsOf, otherSteps, panelEdits, readAgain, useBotSeries } from "@/components/coverage/bot-series";
import { LANE_LOOK } from "@/components/coverage/lane-look";
import { codeNameOf, useProcess, useSaveStep } from "@/components/coverage/process-context";
import {
  LANE_MODE,
  type Lane,
  codeBotName,
  codeDoes,
  codeName,
  hoursAfter,
  laneOf,
  stepLaneLabel,
  stepTodos,
  suggestionOf,
  whoOf,
} from "@/components/coverage/process-lanes";
import { RegisterAgentDialog, UseBotLink } from "@/components/coverage/register-agent-inline";
import { BotSkillLink, MorePeople, PackChip, PersonLink, VacancyLink } from "@/components/coverage/row-links";
import { RunReports } from "@/components/coverage/run-reports";
import { usePackLabel } from "@/components/coverage/step-meta";
import { StepOverrideMenu } from "@/components/coverage/step-override-menu";
import { SubjectAreaSelect } from "@/components/subject-area-select";
import { useUnsavedChangesGuard } from "@/hooks/use-unsaved-changes-guard";
import { useSubjectAreaLabel } from "@/lib/subject-areas";
import {
  type AgentPack,
  type AutomationMode,
  CANDIDATE_MODES,
  CODE_NAME_MAX,
  type CoverageBot,
  type CoverageHuman,
  type CoverageStep,
  type SkillStatus,
  type StepPatch,
  type TodoKey,
  type WorkStep,
} from "@/lib/api/work";

type Translate = ReturnType<typeof useTranslations>;

/** The instruction button's label by the file's state. */
export function instructionLabel(t: Translate, status: SkillStatus): string {
  if (status === "ready") return t("openInstruction");
  if (status === "failed") return t("retryInstruction");
  if (status === "generating") return t("writingInstruction");
  return t("createInstruction");
}

/** The step bot menu's "Add another bot…" - no bot id is ever this. */
const ADD_BOT = "add-bot";

const QUALITY_TEXT = {
  better_than_human: "qualityBetter",
  strong: "qualityStrong",
  draft: "qualityDraft",
  no: "qualityNo",
} as const;

interface StepPanelProps {
  row: CoverageStep;
  /** HRP-1326: the step's note (`WorkStep.notes`, written through the API). */
  notes?: string | null;
  capabilityLabel: (code: string) => string;
  packs: AgentPack[] | null;
  /** HRP-1291: the tenant's bots with an AI role (`coverage.bots`). */
  bots: CoverageBot[];
  /** HRP-1407: every row of the process (`coverage.steps`), and its steps as
   * the page has them stored. */
  steps: CoverageStep[];
  stored: WorkStep[];
  onLoadPacks: () => void;
  onClose: () => void;
  onSkill: () => void;
  onHire: () => void;
  onAssign: (field: AssigneeField) => void;
  onGrounds: (people: CoverageHuman[], count: number) => void;
  onEditHours: () => void;
}

/** The step's change under way, one for the whole panel (`useStepChange`):
 * every control that changes the step is off while it is `busy`, the code's
 * name also while it is saved itself (`naming`). */
interface StepChange {
  busy: boolean;
  naming: boolean;
  /** True when the step was saved. */
  save: (patch: StepPatch) => Promise<boolean>;
}

type SectionProps = StepPanelProps & { change: StepChange };

export function StepPanel(host: StepPanelProps) {
  const { row, onClose } = host;
  const props: SectionProps = { ...host, change: useStepChange(row) };
  const { canEdit, containerId, reload } = useProcess();
  const t = useTranslations("coverage");
  // The two windows that put a bot on the role's other steps too (HRP-1407).
  // They are the panel's, not a section's: a series stopped part-way is
  // answered again from the same window, and the bot it put on this step may
  // be code, which turns the AI section into the code one.
  const [ask, setAsk] = useState<CoverageBot | null>(null);
  const [naming, setNaming] = useState(false);
  const lane = laneOf(row);
  const todos = stepTodos(row);
  const aiLike = lane !== "people";
  const showChecker = row.needs_accountable || !!row.accountable;
  // Opening a step takes the keyboard to it (the panel sits after the map).
  const heading = useRef<HTMLHeadingElement>(null);
  useEffect(() => heading.current?.focus({ preventScroll: true }), [row.step_id]);
  const { goBack, ...keepFocus } = useKeptFocus(props.change, heading);
  // HRP-1326: an empty note, or one of spaces alone, takes no room.
  const note = props.notes?.trim();
  const noteId = useId();

  return (
    <div {...keepFocus} className="break-words text-sm" data-testid="coverage-step-panel" data-step={row.step_id} data-lane={lane}>
      <div className="space-y-2 px-5 pb-4 pt-4">
        <div className="flex items-start justify-between gap-3">
          <p className="min-w-0 text-[11px] font-semibold uppercase tracking-wider text-muted-foreground">
            {row.phase ? t("panelStepPhase", { position: row.position, phase: row.phase }) : t("panelStep", { position: row.position })}
          </p>
          <button
            type="button"
            onClick={onClose}
            className="-mr-1 -mt-1 rounded p-1 text-muted-foreground hover:bg-muted focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
            aria-label={t("panelClose")}
            data-testid="coverage-step-panel-close"
          >
            <X className="size-4" />
          </button>
        </div>
        <h3 ref={heading} tabIndex={-1} className="text-base font-semibold leading-snug focus:outline-none">
          {row.title}
        </h3>
        {row.description && (
          <p className="text-muted-foreground" data-testid={`coverage-description-${row.step_id}`}>
            {row.description}
          </p>
        )}
        {note && (
          // The company's own text: as written, line breaks kept, a long
          // word wrapped inside the panel; a long note scrolls in its own
          // box rather than pushing the bot and the checker down the panel -
          // a box the keyboard reaches and scrolls, named by its heading.
          <div className="text-muted-foreground" data-testid={`coverage-step-notes-${row.step_id}`}>
            <p id={noteId} className="text-[11px] font-semibold uppercase tracking-wider">
              {t("panelNote")}
            </p>
            <div
              role="region"
              tabIndex={0}
              aria-labelledby={noteId}
              className="max-h-40 overflow-y-auto whitespace-pre-wrap rounded-sm [overflow-wrap:anywhere] focus:outline-none focus-visible:ring-2 focus-visible:ring-ring"
            >
              {note}
            </div>
          </div>
        )}
        <SubjectAreaLine row={row} change={props.change} />
      </div>
      {/* HRP-1378: what the split means. What it rests on is WhySection's. */}
      <Section muted>
        <span className={`inline-flex rounded-full px-2 py-0.5 text-xs font-medium ${LANE_LOOK[lane].chip}`} data-testid={`coverage-verdict-${row.step_id}`} data-verdict={row.verdict}>
          {t(stepLaneLabel(row, lane))}
        </span>
        <p className="mt-1.5" data-testid={`coverage-plain-${row.step_id}`}>
          <PlainWords row={row} lane={lane} />
        </p>
        {row.tentative && (
          <p className="mt-1.5 text-xs text-muted-foreground" data-testid={`coverage-tentative-${row.step_id}`}>
            {t("panelTentative")}
          </p>
        )}
      </Section>

      {/* HRP-1324: code does it - a role and the code's name, no bot. */}
      {aiLike && (codeDoes(row) ? <CodeSection {...props} lane={lane} /> : <AiSection {...props} lane={lane} todos={todos} onAsk={setAsk} onName={() => setNaming(true)} />)}
      {showChecker && <CheckerSection {...props} lane={lane} />}
      {!row.ai_step && row.verdict !== "unclassified" && !row.awaits_role && <DoerSection {...props} lane={lane} />}
      {/* Only where a bot does the step: one kept with people has no bot to stand in for. */}
      {row.ai_step && row.candidates_count > 0 && <BackupSection {...props} />}
      <TimeSection {...props} />
      <WhySection {...props} />
      {canEdit && row.in_scope && <OverrideSection {...props} lane={lane} />}
      {ask && <PutBotAsk bot={ask} row={row} steps={props.steps} stored={props.stored} openedFrom={goBack} onClose={() => setAsk(null)} />}
      {naming && row.agent?.pack_id && (
        <RegisterAgentDialog
          packId={row.agent.pack_id}
          packManual={row.agent.pack_manual}
          stepIds={[row.step_id]}
          readyStepIds={row.skill_status === "ready" ? [row.step_id] : []}
          containerId={containerId}
          process={{ row, steps: props.steps, stored: props.stored }}
          testId={botLinkTestId(row)}
          openedFrom={goBack}
          onRegistered={reload}
          onClose={() => setNaming(false)}
        />
      )}
    </div>
  );
}

function Section({
  title,
  tone,
  muted,
  children,
}: {
  title?: string;
  tone?: string;
  muted?: boolean;
  children: React.ReactNode;
}) {
  return (
    <section className={`border-t px-5 py-3.5 ${muted ? "bg-muted/40" : ""}`}>
      {title && (
        <h4 className={`mb-2 text-[11px] font-semibold uppercase tracking-wider ${tone ?? "text-muted-foreground"}`}>{title}</h4>
      )}
      {children}
    </section>
  );
}

/** What the lane means for this step, in a sentence. How well AI does it is
 * said once, in `WhySection` (HRP-1378). */
function PlainWords({ row, lane }: { row: CoverageStep; lane: Lane }) {
  const t = useTranslations("coverage");
  const { canEdit } = useProcess();
  if (row.verdict === "unclassified") return <>{t(canEdit ? "plainUnclassified" : "plainUnclassifiedReadOnly")}</>;
  // HRP-1324: code on the step is not called an AI.
  if (codeDoes(row)) return <>{t(lane === "ai" ? "plainAiCode" : "plainReviewCode")}</>;
  // HRP-1416: an AI lane whose hours are people's - no AI role takes the step.
  if (lane !== "people" && row.hours_lane === "people") return <>{t("plainNoRole")}</>;
  if (lane === "ai") return <>{t("plainAi")}</>;
  if (lane === "review") return <>{t("plainReview")}</>;
  if (row.mode === "blocked_judgment") return <>{t("plainJudgment")}</>;
  if (row.mode === "blocked_physical") return <>{t("plainOnSite")}</>;
  return <>{t("plainAccountability")}</>;
}

function SuggestedCard({
  person,
  testId,
  busy,
  onConfirm,
}: {
  person: CoverageHuman;
  testId: string;
  busy: boolean;
  onConfirm: () => void;
}) {
  const t = useTranslations("coverage");
  const { canEdit } = useProcess();
  return (
    <div className="flex items-center justify-between gap-3 rounded-lg border px-3 py-2.5" data-testid={`${testId}-suggested`} data-employee={person.employee_id}>
      <div className="min-w-0">
        <p className="font-semibold">
          <PersonLink person={person} testId={`${testId}-suggested-link`} />
        </p>
        <p className="text-xs text-muted-foreground">
          {[t("suggested"), person.position, person.score != null ? t("skillsMatch", { score: Math.round(person.score) }) : null]
            .filter(Boolean)
            .join(" · ")}
        </p>
      </div>
      {canEdit && (
        <Button size="sm" disabled={busy} onClick={onConfirm} data-testid={`${testId}-confirm`}>
          {t("confirm")}
        </Button>
      )}
    </div>
  );
}

/** HRP-1281: whose people the step is offered - an editor picks it, a
 *  reader sees it; a step for any department says nothing to a reader. */
function SubjectAreaLine({ row, change }: Pick<SectionProps, "row" | "change">) {
  const t = useTranslations("coverage");
  const { canEdit } = useProcess();
  const label = useSubjectAreaLabel();
  const testId = `coverage-step-subject-area-${row.step_id}`;
  if (!canEdit) {
    return row.subject_area ? (
      <p className="text-xs text-muted-foreground" data-testid={testId}>
        {t("panelSubjectAreaValue", { area: label(row.subject_area) })}
      </p>
    ) : null;
  }
  return (
    <div className="flex items-center gap-2">
      <span className="shrink-0 text-xs text-muted-foreground">{t("panelSubjectArea")}</span>
      <div className="min-w-0 flex-1">
        <SubjectAreaSelect
          value={row.subject_area}
          onChange={(area) => void change.save({ subject_area: area })}
          noneLabel={t("panelSubjectAreaNone")}
          testId={testId}
          disabled={change.busy}
        />
      </div>
    </div>
  );
}

/** The panel's side of the step's changes: the page holds them
 * (`StepChanges`), whichever control or window they came from. */
function useStepChange(row: CoverageStep): StepChange {
  const saveStep = useSaveStep();
  const { held } = useProcess().changes;
  const busy = held.has(row.step_id);
  return {
    busy,
    naming: busy || held.has(codeNameOf(row.step_id)),
    save: (patch) => saveStep(row.step_id, patch),
  };
}

/** A control that goes off, or away with its row, drops the keyboard onto the
 * page's body. Once the change is over it goes back to the control last used -
 * the same one in the new row - or to the step's heading when there is none.
 * With a window still open, its save refused, it goes back to that window: the
 * panel is under it. `goBack` is the same rule for a window that closes: the
 * control that opened it may be gone with the bot a series put on the step
 * (HRP-1407). */
function useKeptFocus({ naming }: StepChange, heading: RefObject<HTMLElement | null>) {
  const panel = useRef<HTMLDivElement>(null);
  const used = useRef<string | undefined>(undefined);
  const waited = useRef(false);
  const goBack = useCallback(
    () =>
      (used.current && panel.current?.querySelector<HTMLElement>(`[data-testid="${used.current}"]:not(:disabled)`)) ||
      heading.current,
    [heading],
  );
  useEffect(() => {
    const over = waited.current && !naming;
    waited.current = naming;
    if (!over || (document.activeElement && document.activeElement !== document.body)) return;
    const openWindow = document.querySelector<HTMLElement>('[data-slot="dialog-content"][data-open]');
    (openWindow || goBack())?.focus({ preventScroll: true });
  }, [naming, goBack]);
  return {
    goBack,
    ref: panel,
    // A menu's items are the panel's to React, not to the page: the control
    // that opened the menu is the one to go back to.
    onFocus: (e: FocusEvent<HTMLElement>) => {
      if (e.currentTarget.contains(e.target)) used.current = e.target.dataset.testid;
    },
  };
}

/** "I have a bot for this" on the step, and the prefix of its window. */
const botLinkTestId = (row: CoverageStep) => `coverage-btn-use-agent-${row.step_id}`;

function AiSection({
  row,
  lane,
  todos,
  packs,
  bots,
  steps,
  onLoadPacks,
  onSkill,
  change,
  onAsk,
  onName,
}: SectionProps & {
  lane: Lane;
  todos: TodoKey[];
  /** Opens "put it on the role's other steps too?". */
  onAsk: (bot: CoverageBot) => void;
  /** Opens the window of "I have a bot for this". */
  onName: () => void;
}) {
  const t = useTranslations("coverage");
  const { canEdit, archived, canRegisterAgent, reload } = useProcess();
  const packLabel = usePackLabel();
  const who = whoOf(row);
  const agent = row.agent;
  const candidate = !!row.mode && CANDIDATE_MODES.includes(row.mode);
  // An instruction is written for an AI role: none named yet, none to write.
  const instruction = candidate && !(row.awaits_role && !agent);
  // HRP-1291: the role's bots for the step's own; a new one is named in the
  // window of "I have a bot for this" - registering is the registry's right.
  const roleBots = bots.filter((b) => b.pack_id === agent?.pack_id);
  const [addingBot, setAddingBot] = useState(false);
  const changeBot = useRef<HTMLButtonElement>(null);
  // HRP-1325: a bot stands on the step only once the company puts it there;
  // the ones that fit (the backend's list, ids of the process's bots) are
  // offered: the bots of the step's role. HRP-1408: one of another role only
  // where no role takes the step - it says its role, and brings it.
  const fitting = row.fitting_bot_ids.flatMap((id) => bots.find((b) => b.agent_id === id) ?? []);
  const put = (bot: CoverageBot) => {
    if (otherSteps(steps, bot.pack_id, row.step_id).length > 0) onAsk(bot);
    else void change.save(panelEdits(row, { id: bot.agent_id, pack_id: bot.pack_id }, [])[0].patch);
  };
  return (
    <Section title={t(lane === "review" ? "panelWhoDrafts" : "panelWhoDoes")}>
      <div className="flex items-start justify-between gap-3">
        <div className="min-w-0">
          <RoleName row={row} />
          {who.kind === "bot" ? (
            <p className="text-xs text-indigo-800 dark:text-indigo-300" data-testid={`coverage-step-bot-${row.step_id}`}>
              {t("botForStep", { name: who.name })}
              {/* HRP-1291: another bot of the step's role; HRP-1325: or none. */}
              {canEdit && agent?.pack_id && (
                <>
                  {" · "}
                  <StepOverrideMenu
                    testId={`coverage-btn-change-bot-${row.step_id}`}
                    trigger={
                      <button ref={changeBot} type="button" aria-label={t("botChangeAria")} className="underline-offset-4 hover:underline disabled:opacity-50" />
                    }
                    options={[
                      ...roleBots.map((b) => ({ value: b.agent_id, label: b.name })),
                      ...(canRegisterAgent ? [{ value: ADD_BOT, label: t("botAddAnother"), testKey: "add" }] : []),
                    ]}
                    value={agent.agent_id}
                    // The company put this bot here, so it can take it off.
                    manual
                    resetLabel={t("botTakeOff")}
                    emptyLabel={t("botNone")}
                    disabled={change.busy}
                    onPick={(id) => (id === ADD_BOT ? setAddingBot(true) : void change.save({ manual_agent_id: id }))}
                  >
                    {t("change")}
                  </StepOverrideMenu>
                </>
              )}
            </p>
          ) : (
            <p className="text-xs text-muted-foreground">
              {who.kind === "assigned" ? t("aiRoleCouldTake") : t("botNone")}
            </p>
          )}
        </div>
        {canRegisterAgent && agent?.pack_id && !agent.agent_id && who.kind !== "assigned" && (
          <UseBotLink testId={botLinkTestId(row)} onClick={onName} />
        )}
      </div>
      {fitting.length > 0 && (
        // ponytail: every bot that fits is listed; fold the tail if a
        // company ever registers dozens that hold the same codes.
        <ul className="mt-2 space-y-1" data-testid={`coverage-fitting-bots-${row.step_id}`}>
          {fitting.map((bot) => (
            <li key={bot.agent_id} className="flex items-center justify-between gap-3 text-xs">
              <span className="min-w-0 truncate text-muted-foreground" title={bot.name}>
                {bot.pack_id === agent?.pack_id || !bot.pack_code
                  ? t("botFits", { name: bot.name })
                  : t("botFitsRole", { name: bot.name, role: packLabel(bot.pack_code) })}
              </span>
              {canEdit && (
                <button
                  type="button"
                  className="shrink-0 text-indigo-700 underline-offset-4 hover:underline disabled:opacity-50 dark:text-indigo-300"
                  disabled={change.busy}
                  onClick={() => put(bot)}
                  data-testid={`coverage-btn-put-bot-${row.step_id}-${bot.agent_id}`}
                >
                  {t("botPut")}
                </button>
              )}
            </li>
          ))}
        </ul>
      )}
      {addingBot && agent?.pack_id && (
        <RegisterAgentDialog
          packId={agent.pack_id}
          // Only the bots of the step's role: one of another role would
          // bring its own role to the step.
          packManual
          stepIds={[row.step_id]}
          readyStepIds={row.skill_status === "ready" ? [row.step_id] : []}
          testId={`coverage-btn-add-bot-${row.step_id}`}
          openedFrom={changeBot}
          onRegistered={reload}
          onClose={() => setAddingBot(false)}
        />
      )}
      {canEdit && candidate && <RoleMenu row={row} packs={packs} onLoadPacks={onLoadPacks} change={change} />}
      {instruction && (
        <div className="mt-3 flex items-start justify-between gap-3 border-t border-dashed pt-3">
          <div className="min-w-0">
            <p className="font-semibold">{t("botInstruction")}</p>
            <p
              className="text-xs text-muted-foreground"
              data-testid={`coverage-skill-status-${row.step_id}`}
              data-status={row.skill_status}
            >
              {t(
                row.skill_status === "ready"
                  ? "botInstructionReady"
                  : // HRP-1323: the step's bot reports its runs - it works without the file.
                    who.kind === "bot" && !row.needs_instruction
                    ? "botInstructionOptional"
                    : "botInstructionHint",
              )}
            </p>
          </div>
          <div className="flex shrink-0 flex-col items-end gap-1.5">
            <Button
              size="sm"
              variant={todos.includes("instructions") ? "default" : "outline"}
              disabled={row.skill_status === "generating" || (!canEdit && row.skill_status !== "ready")}
              title={
                !canEdit && row.skill_status !== "ready"
                  ? t(archived ? "archivedReadOnly" : "instructionReadOnlyHint")
                  : undefined
              }
              onClick={onSkill}
              data-testid={`coverage-btn-get-skill-${row.step_id}`}
            >
              <FileText className="size-4" />
              {instructionLabel(t, row.skill_status)}
            </Button>
            <BotSkillLink step={row} testId={`coverage-link-bot-skill-${row.step_id}`} />
          </div>
        </div>
      )}
      {/* HRP-1295: where a bot does the step - and the runs once reported. */}
      {(who.kind === "bot" || row.runs) && (
        <RunReports row={row} lane={lane} canRegisterAgent={canRegisterAgent && who.kind === "bot"} />
      )}
    </Section>
  );
}

/** HRP-1407: "Put on this step" where the process has more steps of the bot's
 * role without a bot. A series that stopped leaves the question open, to be
 * answered again for the rest. */
function PutBotAsk({
  bot,
  row,
  steps,
  stored,
  openedFrom,
  onClose,
}: Pick<SectionProps, "row" | "steps" | "stored"> & {
  bot: CoverageBot;
  openedFrom: ComponentProps<typeof DialogContent>["finalFocus"];
  onClose: () => void;
}) {
  const t = useTranslations("coverage");
  const { containerId } = useProcess();
  const putSeries = useBotSeries();
  const [saving, setSaving] = useState(false);
  const title = useRef<HTMLHeadingElement>(null);
  const others = otherSteps(steps, bot.pack_id, row.step_id);
  const named = { id: bot.agent_id, pack_id: bot.pack_id };
  const answer = async (all: boolean) => {
    setSaving(true);
    let error: string | null;
    let text: string | null = null;
    try {
      ({ error, text } = await putSeries({
        bot: bot.agent_id,
        edits: panelEdits(row, named, all ? others.map((s) => s.step_id) : []),
        packId: bot.pack_id,
        now: all ? await readAgain(containerId) : null,
        before: botsOf(stored),
      }));
    } catch (err) {
      error = err instanceof Error ? err.message : t("saveFailed");
    }
    setSaving(false);
    if (error) toast.error(error);
    else {
      if (text) toast.success(text);
      onClose();
    }
  };
  return (
    <Dialog open onOpenChange={(next) => !next && !saving && onClose()}>
      <DialogContent className="sm:max-w-md" initialFocus={title} finalFocus={openedFrom}>
        <BotSeriesAsk
          title={title}
          packCode={bot.pack_code}
          others={others}
          row={row}
          saving={saving}
          onAnswer={(all) => void answer(all)}
        />
      </DialogContent>
    </Dialog>
  );
}

/** The step's AI role under "Role" (HRP-1324: one label for AI and code). */
function RoleName({ row }: { row: CoverageStep }) {
  const t = useTranslations("coverage");
  const packLabel = usePackLabel();
  const agent = row.agent;
  return (
    <>
      <p className="text-xs text-muted-foreground">{t("aiRole")}</p>
      <p className="font-semibold" data-testid={`coverage-agent-${row.step_id}`}>
        {agent?.pack_code ? (
          <PackChip code={agent.pack_code} label={packLabel(agent.pack_code)} testId={`coverage-pack-chip-${row.step_id}`} />
        ) : (
          t(row.awaits_role ? "aiRoleChoose" : "aiRoleNone")
        )}
      </p>
    </>
  );
}

/** The role picker: the system's roles and the company's own. */
function RoleMenu({
  row,
  packs,
  onLoadPacks,
  change,
}: Pick<SectionProps, "row" | "packs" | "onLoadPacks" | "change">) {
  const t = useTranslations("coverage");
  const tc = useTranslations("common");
  const packLabel = usePackLabel();
  const agent = row.agent;
  return (
    <StepOverrideMenu
      testId={`coverage-btn-change-pack-${row.step_id}`}
      trigger={<button type="button" className="mt-1.5 text-xs text-indigo-700 dark:text-indigo-300 underline-offset-4 hover:underline disabled:opacity-50" />}
      options={
        packs &&
        packs.map((pack) =>
          pack.tenant_id
            ? { value: pack.id, label: t("ownPack", { name: pack.title_en }), testKey: `own-${pack.code}` }
            : { value: pack.id, label: packLabel(pack.code), testKey: pack.code },
        )
      }
      value={agent?.pack_id ?? null}
      manual={!!agent?.pack_manual}
      resetLabel={t("manualReset")}
      emptyLabel={tc("loading")}
      onOpen={onLoadPacks}
      disabled={change.busy}
      onPick={(id) => void change.save({ manual_pack_id: id })}
    >
      {agent ? t("changeAiRole") : t("setAiRole")}
    </StepOverrideMenu>
  );
}

/** HRP-1324 (QA 21.12): who does a step code does - the role it covers,
 * which can be changed, and the code's name, typed by the company. The
 * field holds the typed name alone; the step's code bot names the code
 * until one is typed, as the field's placeholder. No bot is picked here and
 * no bot instruction written; the run reports are there where a bot stands
 * to send them. "Not done by code" makes it an AI step again. */
function CodeSection({ row, lane, packs, onLoadPacks, change }: SectionProps & { lane: Lane }) {
  const t = useTranslations("coverage");
  const { canEdit, canRegisterAgent } = useProcess();
  // The name shown is the bot's where none is stored (`codeName`).
  const shown = codeName(row);
  const testId = `coverage-code-name-${row.step_id}`;
  return (
    <Section title={t(lane === "review" ? "panelWhoDrafts" : "panelWhoDoes")}>
      <RoleName row={row} />
      {canEdit && <RoleMenu row={row} packs={packs} onLoadPacks={onLoadPacks} change={change} />}
      {canEdit ? (
        // A save reads the coverage again: the field starts from it.
        <CodeNameForm key={row.code_name ?? ""} row={row} change={change} testId={testId} />
      ) : (
        shown && (
          <p className="mt-3" data-testid={testId}>
            <span className="text-xs text-muted-foreground">{t("codeName")}</span>
            <span className="block font-semibold">{shown}</span>
          </p>
        )
      )}
      {canEdit && (
        <button
          type="button"
          className="mt-2 text-xs text-indigo-700 dark:text-indigo-300 underline-offset-4 hover:underline disabled:opacity-50"
          disabled={change.busy}
          // The field keeps the keyboard: a name typed and not left is not
          // saved, and paid for, only to be taken off by this very press.
          onMouseDown={(e) => e.preventDefault()}
          // A clean AI step: the flag and the name off, and the code bot off
          // the step - one standing, or one left on it that would stand again
          // under its old role; only an AI bot standing there stays.
          onClick={() =>
            void change.save({
              by_code: false,
              code_name: null,
              ...(row.agent?.agent_id && row.agent.agent_category !== "code" ? {} : { manual_agent_id: null }),
            })
          }
          data-testid={`coverage-btn-not-code-${row.step_id}`}
        >
          {t("notByCode")}
        </button>
      )}
      {row.agent?.agent_id && <RunReports row={row} lane={lane} canRegisterAgent={canRegisterAgent} />}
    </Section>
  );
}

/** The code's name, saved on leaving the field or on Enter; mounted anew
 * for another stored name. */
function CodeNameForm({ row, change, testId }: Pick<SectionProps, "row" | "change"> & { testId: string }) {
  const t = useTranslations("coverage");
  const inputId = useId();
  // The stored name, what the field starts from and is compared with.
  const stored = row.code_name ?? "";
  const [draft, setDraft] = useState(stored);
  useUnsavedChangesGuard(draft.trim() !== stored);
  return (
    <form
      className="mt-3"
      onSubmit={(e) => {
        e.preventDefault();
        (e.currentTarget.elements.namedItem("code_name") as HTMLInputElement).blur();
      }}
    >
      <label htmlFor={inputId} className="text-xs text-muted-foreground">
        {t("codeName")}
      </label>
      <Input
        id={inputId}
        name="code_name"
        defaultValue={stored}
        maxLength={CODE_NAME_MAX}
        // What a cleared field falls back to: the code bot's name.
        placeholder={codeBotName(row) ?? t("codeNamePlaceholder")}
        disabled={change.naming}
        onChange={(e) => setDraft(e.currentTarget.value)}
        onBlur={(e) => {
          // Off under the keyboard, not left: the step's own change is out.
          if (change.naming) return;
          const next = e.currentTarget.value.trim();
          if (next !== stored) void change.save({ code_name: next || null });
        }}
        data-testid={testId}
      />
    </form>
  );
}

function CheckerSection({ row, lane, onAssign, change }: SectionProps & { lane: Lane }) {
  const t = useTranslations("coverage");
  const { canEdit } = useProcess();
  const review = lane === "review";
  const title = t(review ? "panelWhoChecks" : "panelWhoAnswers");
  const suggested = row.accountable ? null : suggestionOf(row);
  if (row.accountable)
    return (
      <Section title={title}>
        <div className="flex items-center justify-between gap-3" data-testid={`coverage-accountable-${row.step_id}`}>
          <p className="min-w-0">
            <PersonLink person={row.accountable} testId={`coverage-link-accountable-${row.step_id}`} />
            {row.accountable.position && <span className="text-xs text-muted-foreground"> · {row.accountable.position}</span>}
          </p>
          {canEdit && (
            <Button size="sm" variant="outline" onClick={() => onAssign("accountable_employee_id")} data-testid={`coverage-btn-assign-accountable-${row.step_id}`}>
              {t("change")}
            </Button>
          )}
        </div>
      </Section>
    );
  return (
    <Section title={t("notSetTitle", { title })} tone="text-orange-700 dark:text-orange-400">
      <p className="mb-2.5 text-xs text-muted-foreground">{t(review ? "checkerWhy" : "ownerWhy")}</p>
      {suggested && (
        <SuggestedCard
          person={suggested}
          testId={`coverage-accountable-${row.step_id}`}
          busy={change.busy}
          onConfirm={() => void change.save({ accountable_employee_id: suggested.employee_id })}
        />
      )}
      {canEdit && (
        <button
          type="button"
          className="mt-2 text-xs text-indigo-700 dark:text-indigo-300 underline-offset-4 hover:underline"
          onClick={() => onAssign("accountable_employee_id")}
          data-testid={`coverage-btn-assign-accountable-${row.step_id}`}
        >
          {t(suggested ? "chooseSomeoneElse" : "chooseSomeone")}
        </button>
      )}
    </Section>
  );
}

function DoerSection({
  row,
  lane,
  capabilityLabel,
  onAssign,
  onHire,
  onGrounds,
  change,
}: SectionProps & { lane: Lane }) {
  const t = useTranslations("coverage");
  const { canEdit, canOpenHireNeed } = useProcess();
  const who = whoOf(row);
  // Under an AI lane's "Who does it" this is the person instead of the AI.
  const title = t(lane === "people" ? "panelWhoDoes" : "panelPersonInstead");

  if (who.kind === "assigned") {
    const [first, ...rest] = who.people;
    const missing = who.people.slice(1).reduce((left, e) => left.filter((c) => e.missing_codes.includes(c)), first.missing_codes);
    return (
      <Section title={title}>
        <div className="flex items-center justify-between gap-3" data-testid={`coverage-executor-${row.step_id}`}>
          <p className="min-w-0">
            <PersonLink person={first} testId={`coverage-link-executor-${row.step_id}`} />
            {first.position && <span className="text-xs text-muted-foreground"> · {first.position}</span>}{" "}
            <MorePeople people={rest} testId={`coverage-executor-more-${row.step_id}`} />
          </p>
          {canEdit && (
            <Button size="sm" variant="outline" onClick={() => onAssign("executor_employee_ids")} data-testid={`coverage-btn-assign-executor-${row.step_id}`}>
              {t("change")}
            </Button>
          )}
        </div>
        {missing.length > 0 && (
          <p className="mt-1.5 text-xs text-amber-700 dark:text-amber-400" data-testid={`coverage-executor-unmatched-${row.step_id}`}>
            {t("panelMissingSkills", { capabilities: missing.map(capabilityLabel).join(", ") })}
          </p>
        )}
      </Section>
    );
  }

  const suggested = who.kind === "suggested" ? who.person : null;
  const people = row.candidates.length ? row.candidates : row.human ? [row.human] : [];
  const developable = row.developable;
  return (
    <Section
      title={suggested ? t("notSetTitle", { title }) : t("nobodyTitle", { title })}
      tone={suggested ? "text-orange-700 dark:text-orange-400" : "text-rose-700 dark:text-rose-400"}
    >
      {suggested ? (
        <>
          <SuggestedCard
            person={suggested}
            testId={`coverage-executor-${row.step_id}`}
            busy={change.busy}
            onConfirm={() => void change.save({ executor_employee_ids: [suggested.employee_id] })}
          />
          {people.some((p) => p.grounds.length) && (
            <button
              type="button"
              className="mt-2 inline-flex items-center gap-0.5 text-xs text-indigo-700 dark:text-indigo-300 underline-offset-4 hover:underline"
              onClick={() => onGrounds(people, row.candidates_count)}
              data-testid={`coverage-btn-grounds-${row.step_id}`}
            >
              {t("seeWhy", { count: row.candidates_count })}
              <ChevronRight className="size-3" />
            </button>
          )}
        </>
      ) : (
        <>
          <p className="mb-2.5 text-muted-foreground" data-testid={`coverage-nobody-${row.step_id}`}>
            {t(row.verdict === "gap" ? "nobodyWhyGap" : "nobodyWhyPeople")}
          </p>
          {/* HRP-1281: of the step's area, assessed at or below the bar -
              they leave the step open, the drawer offers their development plan. */}
          {developable.length > 0 && (
            <button
              type="button"
              className="mb-2.5 inline-flex items-center gap-0.5 text-left text-xs text-indigo-700 dark:text-indigo-300 underline-offset-4 hover:underline"
              onClick={() => onGrounds(developable, row.developable_count)}
              data-testid={`coverage-developable-${row.step_id}`}
            >
              {t("developable", {
                people: developable
                  .slice(0, 3)
                  .map((p) => t("developablePerson", { name: p.name, score: p.score ?? 0 }))
                  .join(" · "),
              })}
              <ChevronRight className="size-3" />
            </button>
          )}
        </>
      )}
      {row.hire_need && (
        <p className="mt-2 text-xs">
          <VacancyLink need={row.hire_need} label={t("goToVacancy")} testId={`coverage-link-vacancy-${row.step_id}`} />
        </p>
      )}
      {canEdit && (
        <div className="mt-2 flex flex-wrap gap-2">
          <Button
            size="sm"
            variant={suggested ? "ghost" : "default"}
            className={suggested ? "h-auto px-0 text-xs text-indigo-700 dark:text-indigo-300 hover:bg-transparent hover:underline" : ""}
            onClick={() => onAssign("executor_employee_ids")}
            data-testid={`coverage-btn-assign-executor-${row.step_id}`}
          >
            {t(suggested ? "chooseSomeoneElse" : "assignSomeone")}
          </Button>
          {row.verdict === "gap" && !row.hire_need && canOpenHireNeed && (
            <Button size="sm" variant="outline" onClick={onHire} data-testid={`coverage-btn-hire-${row.step_id}`}>
              {t("openHireNeedOne")}
            </Button>
          )}
        </div>
      )}
    </Section>
  );
}

function BackupSection({ row, onGrounds }: StepPanelProps) {
  const t = useTranslations("coverage");
  const people = row.candidates;
  const count = row.candidates_count;
  const first = people[0] ?? row.human;
  if (!first) return null;
  return (
    <Section title={t("panelBotDown")}>
      <p data-testid={`coverage-human-${row.step_id}`}>
        {t("botDownPeople", { name: first.name, count: count - 1 })}{" "}
        {people.some((p) => p.grounds.length) && (
          <button
            type="button"
            className="text-indigo-700 dark:text-indigo-300 underline-offset-4 hover:underline"
            onClick={() => onGrounds(people, count)}
            data-testid={`coverage-btn-grounds-${row.step_id}`}
          >
            {t("seeWho")}
          </button>
        )}
      </p>
    </Section>
  );
}

function TimeSection({ row, onEditHours }: StepPanelProps) {
  const t = useTranslations("coverage");
  const { canEdit } = useProcess();
  const locale = useLocale();
  const round = (value: number) => Math.round(value).toLocaleString(locale);
  const after = hoursAfter(row);
  // HRP-1416: the time reads by the lane it counts in, not by the step's.
  const lane = row.hours_lane ?? "people";
  return (
    <Section title={t("panelTime")}>
      <div className="flex items-baseline justify-between gap-3">
        <p className="text-[15px] font-semibold tabular-nums" data-testid={`coverage-step-hours-${row.step_id}`}>
          {row.hours_per_year === null
            ? t("noHours")
            : lane === "people"
              ? t("hoursAYear", { hours: round(row.hours_per_year) })
              : t("hoursBeforeAfterAYear", { before: round(row.hours_per_year), after: round(after ?? 0) })}
        </p>
        {canEdit && (
          <button type="button" className="text-xs text-indigo-700 dark:text-indigo-300 underline-offset-4 hover:underline" onClick={onEditHours} data-testid={`coverage-btn-step-hours-${row.step_id}`}>
            {t("edit")}
          </button>
        )}
      </div>
      {row.hours_per_year !== null && (
        <p className="mt-0.5 text-xs text-muted-foreground">
          {row.verdict === "unclassified"
            ? t("timeUnclassified")
            : lane === "review"
            ? t("timeReview", { share: row.review_human_share ?? 0 })
            : lane === "ai"
              ? t("timeAi")
              : t("timePeople")}
        </p>
      )}
    </Section>
  );
}

/** What the split rests on: the capabilities, how well AI has them, the
 * company's hand. A step not split yet has nothing to say here (HRP-1378). */
function WhySection({ row, capabilityLabel }: StepPanelProps) {
  const t = useTranslations("coverage");
  if (row.verdict === "unclassified") return null;
  const needs = row.codes.map(capabilityLabel);
  return (
    <section className="border-t px-5 py-3">
      <details className="group" data-testid={`coverage-why-${row.step_id}`}>
        <summary className="flex cursor-pointer list-none items-center gap-1 font-medium [&::-webkit-details-marker]:hidden">
          <ChevronRight className="size-4 transition-transform group-open:rotate-90" aria-hidden="true" />
          {t("panelWhy")}
        </summary>
        <div className="mt-2 space-y-1.5 text-muted-foreground">
          <p>
            {needs.length ? t("whyNeeds", { capabilities: needs.join(", ") }) : t("whyNoCapabilities")}
          </p>
          {/* No light on an AI nobody picked yet (HRP-863), nor on a step
              code does (HRP-1324). A draft on a check is the lane itself,
              said above in the grey block (HRP-1378). */}
          {row.quality && !row.awaits_role && !codeDoes(row) && !(laneOf(row) === "review" && row.quality === "draft") && (
            <p data-testid={`coverage-quality-${row.step_id}`} data-quality={row.quality}>
              {t(QUALITY_TEXT[row.quality])}
            </p>
          )}
          {row.mode_manual && <p>{t("whyManual")}</p>}
        </div>
      </details>
    </section>
  );
}

function OverrideSection({ row, lane, change }: SectionProps & { lane: Lane }) {
  const t = useTranslations("coverage");
  const tc = useTranslations("common");
  const lanes: Lane[] = ["ai", "review", "people"];
  return (
    <section className="border-t px-5 py-3">
      <details className="group">
        <summary className="flex cursor-pointer list-none items-center gap-1 font-medium [&::-webkit-details-marker]:hidden">
          <ChevronRight className="size-4 transition-transform group-open:rotate-90" aria-hidden="true" />
          {t("panelOverride")}
        </summary>
        <div className="mt-2 space-y-2">
          <p className="text-xs text-muted-foreground">{t("overrideHint")}</p>
          <StepOverrideMenu
            testId={`coverage-btn-change-mode-${row.step_id}`}
            trigger={<Button size="sm" variant="outline" />}
            // HRP-1324: the step's own words, as its chip - code is not called AI.
            options={lanes.map((l) => ({ value: LANE_MODE[l], label: t(stepLaneLabel(row, l)), testKey: LANE_MODE[l] }))}
            value={LANE_MODE[lane]}
            manual={row.mode_manual}
            resetLabel={t("manualReset")}
            emptyLabel={tc("loading")}
            disabled={change.busy}
            onPick={(mode) => void change.save({ manual_mode: mode as AutomationMode | null })}
          >
            {t(stepLaneLabel(row, lane))}
          </StepOverrideMenu>
        </div>
      </details>
    </section>
  );
}
