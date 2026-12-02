"use client";

// HRP-1280: everything about one step, opened from the map or the table -
// who does it, who checks or answers for it (a suggestion from the team's
// assessments, confirmed in one click), the bot and its instruction, who
// can step in if the bot is down, the time, why the split is what it is,
// and the hand override. The mode and the AI quality live here, not on the
// rows.

import { useEffect, useRef, useState } from "react";
import { useLocale, useTranslations } from "next-intl";
import { toast } from "sonner";
import { ChevronRight, FileText, X } from "lucide-react";

import { Button } from "@/components/ui/button";
import type { AssigneeField } from "@/components/coverage/assign-person-dialog";
import { LANE_LOOK } from "@/components/coverage/lane-look";
import {
  LANE_LABEL,
  type Lane,
  type TodoContext,
  awaitingRole,
  hoursAfter,
  laneOf,
  stepTodos,
  suggestionOf,
  whoOf,
} from "@/components/coverage/process-lanes";
import { RegisterAgentInline } from "@/components/coverage/register-agent-inline";
import { MorePeople, PackChip, PersonLink, VacancyLink } from "@/components/coverage/row-links";
import { usePackLabel } from "@/components/coverage/step-meta";
import { StepOverrideMenu } from "@/components/coverage/step-override-menu";
import {
  type AgentPack,
  type AutomationMode,
  CANDIDATE_MODES,
  type CoverageHuman,
  type CoverageStep,
  type SkillStatus,
  type StepPatch,
  type TodoKey,
  type WorkStep,
  workApi,
} from "@/lib/api/work";

type Translate = ReturnType<typeof useTranslations>;

/** The instruction button's label by the file's state. */
export function instructionLabel(t: Translate, status: SkillStatus): string {
  if (status === "ready") return t("openInstruction");
  if (status === "failed") return t("retryInstruction");
  if (status === "generating") return t("writingInstruction");
  return t("createInstruction");
}

/** A hand override puts the step in a lane; one mode stands for each. */
const LANE_MODE: Record<Lane, AutomationMode> = {
  ai: "automatable",
  review: "draft_then_review",
  people: "blocked_judgment",
};

const QUALITY_TEXT = {
  better_than_human: "qualityBetter",
  strong: "qualityStrong",
  draft: "qualityDraft",
  no: "qualityNo",
} as const;

interface StepPanelProps {
  row: CoverageStep;
  ctx: TodoContext;
  canEdit: boolean;
  canOpenHireNeed: boolean;
  canRegisterAgent: boolean;
  capabilityLabel: (code: string) => string;
  packs: AgentPack[] | null;
  onLoadPacks: () => void;
  onClose: () => void;
  onSkill: () => void;
  onHire: () => void;
  onAssign: (field: AssigneeField) => void;
  onGrounds: (people: CoverageHuman[], count: number) => void;
  onEditHours: () => void;
  onOverride: (patch: StepPatch) => void;
  /** A person was confirmed here: the saved step, for the page's copy. */
  onSaved: (step: WorkStep) => void;
  /** Something outside the steps changed (a bot was connected). */
  onChanged: () => void;
}

export function StepPanel(props: StepPanelProps) {
  const { row, ctx, canEdit, onClose } = props;
  const t = useTranslations("coverage");
  const lane = laneOf(row);
  const todos = stepTodos(row, ctx);
  const aiLike = lane !== "people";
  const showChecker = row.needs_accountable || !!row.accountable;
  // Opening a step takes the keyboard to it (the panel sits after the map).
  const heading = useRef<HTMLHeadingElement>(null);
  useEffect(() => heading.current?.focus({ preventScroll: true }), [row.step_id]);
  const agentStep = row.verdict === "agent" && !!row.agent;

  return (
    <div className="text-sm" data-testid="coverage-step-panel" data-step={row.step_id} data-lane={lane}>
      <div className="space-y-2 px-5 pb-4 pt-4">
        <div className="flex items-start justify-between gap-3">
          <p className="text-[11px] font-semibold uppercase tracking-wider text-muted-foreground">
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
        <span className={`inline-flex rounded-full px-2 py-0.5 text-xs font-medium ${LANE_LOOK[lane].chip}`} data-testid={`coverage-verdict-${row.step_id}`} data-verdict={row.verdict}>
          {t(LANE_LABEL[lane])}
        </span>
        {row.description && (
          <p className="text-muted-foreground" data-testid={`coverage-description-${row.step_id}`}>
            {row.description}
          </p>
        )}
      </div>
      <Section muted>
        <p data-testid={`coverage-plain-${row.step_id}`}>
          <PlainWords row={row} lane={lane} canEdit={canEdit} />
        </p>
        {row.tentative && (
          <p className="mt-1.5 text-xs text-muted-foreground" data-testid={`coverage-tentative-${row.step_id}`}>
            {t("panelTentative")}
          </p>
        )}
      </Section>

      {aiLike && <AiSection {...props} lane={lane} todos={todos} />}
      {showChecker && <CheckerSection {...props} lane={lane} />}
      {(!aiLike || !agentStep) && row.verdict !== "unclassified" && !awaitingRole(row) && (
        <DoerSection {...props} lane={lane} />
      )}
      {/* Only where a bot does the step: one kept with people has no bot to stand in for. */}
      {agentStep && aiLike && (row.candidates_count ?? 0) > 0 && <BackupSection {...props} />}
      <TimeSection {...props} lane={lane} />
      <WhySection {...props} />
      {canEdit && row.in_scope && <OverrideSection {...props} lane={lane} />}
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

/** What the lane means for this step, and why, in one or two sentences. */
function PlainWords({ row, lane, canEdit }: { row: CoverageStep; lane: Lane; canEdit: boolean }) {
  const t = useTranslations("coverage");
  if (row.verdict === "unclassified") return <>{t(canEdit ? "plainUnclassified" : "plainUnclassifiedReadOnly")}</>;
  // No light on an AI nobody picked yet (HRP-863).
  const quality = row.quality && !awaitingRole(row) ? ` ${t(QUALITY_TEXT[row.quality])}` : "";
  if (lane === "ai") return <>{t("plainAi") + quality}</>;
  if (lane === "review") return <>{t("plainReview") + quality}</>;
  if (row.mode === "blocked_judgment") return <>{t("plainJudgment")}</>;
  if (row.mode === "blocked_physical") return <>{t("plainOnSite")}</>;
  return <>{t("plainAccountability")}</>;
}

function SuggestedCard({
  person,
  testId,
  canEdit,
  saving,
  onConfirm,
}: {
  person: CoverageHuman;
  testId: string;
  canEdit: boolean;
  saving: boolean;
  onConfirm: () => void;
}) {
  const t = useTranslations("coverage");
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
        <Button size="sm" disabled={saving} onClick={onConfirm} data-testid={`${testId}-confirm`}>
          {t("confirm")}
        </Button>
      )}
    </div>
  );
}

function usePatch(stepId: string, onSaved: (step: WorkStep) => void) {
  const t = useTranslations("coverage");
  const [saving, setSaving] = useState(false);
  const save = async (patch: StepPatch) => {
    setSaving(true);
    try {
      onSaved(await workApi.updateStep(stepId, patch));
    } catch (err) {
      toast.error(err instanceof Error ? err.message : t("saveFailed"));
    } finally {
      setSaving(false);
    }
  };
  return { saving, save };
}

function AiSection({
  row,
  lane,
  todos,
  canEdit,
  canRegisterAgent,
  packs,
  onLoadPacks,
  onOverride,
  onSkill,
  onChanged,
}: StepPanelProps & { lane: Lane; todos: TodoKey[] }) {
  const t = useTranslations("coverage");
  const tc = useTranslations("common");
  const packLabel = usePackLabel();
  const who = whoOf(row);
  const agent = row.agent;
  const candidate = !!row.mode && CANDIDATE_MODES.includes(row.mode);
  // An instruction is written for an AI role: none named yet, none to write.
  const instruction = candidate && !(awaitingRole(row) && !agent);
  return (
    <Section title={t(lane === "review" ? "panelWhoDrafts" : "panelWhoDoes")}>
      <div className="flex items-start justify-between gap-3">
        <div className="min-w-0">
          <p className="text-xs text-muted-foreground">{t("aiRole")}</p>
          <p className="font-semibold" data-testid={`coverage-agent-${row.step_id}`}>
            {agent?.pack_code ? (
              <PackChip code={agent.pack_code} label={packLabel(agent.pack_code)} testId={`coverage-pack-chip-${row.step_id}`} />
            ) : (
              t(awaitingRole(row) ? "aiRoleChoose" : "aiRoleNone")
            )}
          </p>
          <p className={`text-xs ${who.kind === "bot" ? "text-indigo-800 dark:text-indigo-300" : "text-muted-foreground"}`}>
            {who.kind === "bot"
              ? t("botInUse", { name: who.name })
              : who.kind === "assigned"
                ? t("aiRoleCouldTake")
                : t("botNone")}
          </p>
        </div>
        {canRegisterAgent && agent?.pack_id && !agent.agent_id && who.kind !== "assigned" && (
          <RegisterAgentInline
            packId={agent.pack_id}
            codes={row.codes}
            packManual={agent.pack_manual}
            testId={`coverage-btn-use-agent-${row.step_id}`}
            onRegistered={onChanged}
          />
        )}
      </div>
      {canEdit && candidate && (
        <StepOverrideMenu
          testId={`coverage-btn-change-pack-${row.step_id}`}
          trigger={<button type="button" className="mt-1.5 text-xs text-indigo-700 dark:text-indigo-300 underline-offset-4 hover:underline" />}
          options={
            packs &&
            packs.map((pack) =>
              pack.tenant_id
                ? { value: pack.id, label: t("ownPack", { name: pack.title_en }), testKey: `own-${pack.code}` }
                : { value: pack.id, label: packLabel(pack.code), testKey: pack.code },
            )
          }
          value={agent?.pack_id ?? null}
          manual={agent?.pack_manual ?? false}
          resetLabel={t("manualReset")}
          emptyLabel={tc("loading")}
          onOpen={onLoadPacks}
          onPick={(id) => onOverride({ manual_pack_id: id })}
        >
          {agent ? t("changeAiRole") : t("setAiRole")}
        </StepOverrideMenu>
      )}
      {instruction && (
        <div className="mt-3 flex items-start justify-between gap-3 border-t border-dashed pt-3">
          <div className="min-w-0">
            <p className="font-semibold">{t("botInstruction")}</p>
            <p
              className="text-xs text-muted-foreground"
              data-testid={`coverage-skill-status-${row.step_id}`}
              data-status={row.skill_status}
            >
              {t(row.skill_status === "ready" ? "botInstructionReady" : "botInstructionHint")}
            </p>
          </div>
          <Button
            size="sm"
            variant={todos.includes("instructions") ? "default" : "outline"}
            disabled={row.skill_status === "generating" || (!canEdit && row.skill_status !== "ready")}
            title={!canEdit && row.skill_status !== "ready" ? t("instructionReadOnlyHint") : undefined}
            onClick={onSkill}
            data-testid={`coverage-btn-get-skill-${row.step_id}`}
          >
            <FileText className="size-4" />
            {instructionLabel(t, row.skill_status)}
          </Button>
        </div>
      )}
    </Section>
  );
}

function CheckerSection({ row, lane, canEdit, onAssign, onSaved }: StepPanelProps & { lane: Lane }) {
  const t = useTranslations("coverage");
  const { saving, save } = usePatch(row.step_id, onSaved);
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
          canEdit={canEdit}
          saving={saving}
          onConfirm={() => void save({ accountable_employee_id: suggested.employee_id })}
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
  canEdit,
  canOpenHireNeed,
  capabilityLabel,
  onAssign,
  onHire,
  onGrounds,
  onSaved,
}: StepPanelProps & { lane: Lane }) {
  const t = useTranslations("coverage");
  const { saving, save } = usePatch(row.step_id, onSaved);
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
  const people = row.candidates?.length ? row.candidates : row.human ? [row.human] : [];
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
            canEdit={canEdit}
            saving={saving}
            onConfirm={() => void save({ executor_employee_ids: [suggested.employee_id] })}
          />
          {people.some((p) => p.grounds?.length) && (
            <button
              type="button"
              className="mt-2 inline-flex items-center gap-0.5 text-xs text-indigo-700 dark:text-indigo-300 underline-offset-4 hover:underline"
              onClick={() => onGrounds(people, row.candidates_count ?? people.length)}
              data-testid={`coverage-btn-grounds-${row.step_id}`}
            >
              {t("seeWhy", { count: row.candidates_count ?? people.length })}
              <ChevronRight className="size-3" />
            </button>
          )}
        </>
      ) : (
        <p className="mb-2.5 text-muted-foreground" data-testid={`coverage-nobody-${row.step_id}`}>
          {t(row.verdict === "gap" ? "nobodyWhyGap" : "nobodyWhyPeople")}
        </p>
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
  const people = row.candidates ?? [];
  const count = row.candidates_count ?? people.length;
  const first = people[0] ?? row.human;
  if (!first) return null;
  return (
    <Section title={t("panelBotDown")}>
      <p data-testid={`coverage-human-${row.step_id}`}>
        {t("botDownPeople", { name: first.name, count: count - 1 })}{" "}
        {people.some((p) => p.grounds?.length) && (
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

function TimeSection({ row, lane, canEdit, onEditHours }: StepPanelProps & { lane: Lane }) {
  const t = useTranslations("coverage");
  const locale = useLocale();
  const round = (value: number) => Math.round(value).toLocaleString(locale);
  const after = hoursAfter(row);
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

function WhySection({ row, capabilityLabel }: StepPanelProps) {
  const t = useTranslations("coverage");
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
            {needs.length
              ? t("whyNeeds", { capabilities: needs.join(", ") })
              : row.verdict === "unclassified"
                ? t("plainUnclassifiedReadOnly")
                : t("whyNoCapabilities")}
          </p>
          {row.quality && !awaitingRole(row) && (
            <p data-testid={`coverage-quality-${row.step_id}`} data-quality={row.quality}>
              {t(QUALITY_TEXT[row.quality])}
            </p>
          )}
          {row.mode_manual && <p>{t("whyManual")}</p>}
          {row.tentative && <p>{t("tentativeVerdictHint")}</p>}
        </div>
      </details>
    </section>
  );
}

function OverrideSection({ row, lane, onOverride }: StepPanelProps & { lane: Lane }) {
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
            options={lanes.map((l) => ({ value: LANE_MODE[l], label: t(LANE_LABEL[l]), testKey: LANE_MODE[l] }))}
            value={LANE_MODE[lane]}
            manual={row.mode_manual ?? false}
            resetLabel={t("manualReset")}
            emptyLabel={tc("loading")}
            onPick={(mode) => onOverride({ manual_mode: mode as AutomationMode | null })}
          >
            {t(LANE_LABEL[lane])}
          </StepOverrideMenu>
        </div>
      </details>
    </section>
  );
}
