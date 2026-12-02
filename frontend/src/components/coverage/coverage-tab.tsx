"use client";

// HRP-760 / HRP-1280: the coverage of a process - loaded once for the page
// (`useCoverage`), shown as the hours card and To finish above the tabs and
// as the Map or the Table under them (`ProcessView`). Both views open one
// step panel, which holds every action on a step; the dialogs it opens -
// assign, hire, bot instruction, hours, match grounds - live here.

import { useCallback, useEffect, useMemo, useState, useSyncExternalStore } from "react";
import { useTranslations } from "next-intl";
import { toast } from "sonner";

import { Sheet, SheetContent, SheetTitle } from "@/components/ui/sheet";
import { type AssigneeField, AssignPersonDialog } from "@/components/coverage/assign-person-dialog";
import { useCapabilityLabel } from "@/components/coverage/capability-label";
import { HireFromStepDialog } from "@/components/coverage/hire-from-step-dialog";
import { HoursEditor } from "@/components/coverage/hours-editor";
import { MatchGroundsDrawer } from "@/components/coverage/match-grounds-drawer";
import { ProcessMap } from "@/components/coverage/process-map";
import { type TodoContext, suggestionOf } from "@/components/coverage/process-lanes";
import { ProcessTable } from "@/components/coverage/process-table";
import { SkillDialog } from "@/components/coverage/skill-dialog";
import { StepPanel } from "@/components/coverage/step-panel";
import { type SkillWatch, useFollowSkills } from "@/components/coverage/use-skill-watch";
import {
  type AgentPack,
  type Coverage,
  type CoverageHuman,
  type CoverageStep,
  type Primitive,
  type StepPatch,
  type TodoKey,
  type WorkStep,
  workApi,
} from "@/lib/api/work";

const MAPPING_POLL_MS = 10_000;
const MAPPING_POLL_LIMIT = 30;

/** The coverage of a process and its reload, with the polls that keep it
 * fresh: the competence mapping in a worker, and the bot instructions
 * being written (HRP-1192). */
export function useCoverage(containerId: string, skillWatch?: SkillWatch) {
  const [coverage, setCoverage] = useState<Coverage | null>(null);
  const [failed, setFailed] = useState(false);
  const load = useCallback(async () => {
    try {
      setCoverage(await workApi.getCoverage(containerId));
      setFailed(false);
    } catch {
      setFailed(true);
    }
  }, [containerId]);

  useEffect(() => {
    // The state writes happen after the await, not in the effect body.
    // eslint-disable-next-line react-hooks/set-state-in-effect
    void load();
  }, [load]);

  useFollowSkills(skillWatch, coverage?.steps, load);

  // Bounded: once the budget is spent the screen no longer refreshes on its
  // own, so the banner that promises it goes.
  const mappingPending = coverage?.mapping_pending ?? false;
  const [pollExhausted, setPollExhausted] = useState(false);
  useEffect(() => {
    if (!mappingPending) return;
    let polls = 0;
    const timer = window.setInterval(() => {
      polls += 1;
      if (polls > MAPPING_POLL_LIMIT) {
        window.clearInterval(timer);
        setPollExhausted(true);
        return;
      }
      void load();
    }, MAPPING_POLL_MS);
    return () => {
      window.clearInterval(timer);
      setPollExhausted(false);
    };
  }, [mappingPending, load]);

  return { coverage, failed, load, refining: mappingPending && !pollExhausted };
}

/** The panel sits beside the map from 1280 px on, and slides over below. */
const WIDE = "(min-width: 1280px)";
function useWide(): boolean {
  return useSyncExternalStore(
    (notify) => {
      const query = window.matchMedia?.(WIDE);
      query?.addEventListener("change", notify);
      return () => query?.removeEventListener("change", notify);
    },
    () => window.matchMedia?.(WIDE).matches ?? true,
    () => true,
  );
}

interface ProcessViewProps {
  view: "map" | "table";
  containerId: string;
  coverage: Coverage;
  ctx: TodoContext;
  steps: WorkStep[];
  primitives: Primitive[];
  canEdit: boolean;
  canOpenHireNeed: boolean;
  canRegisterAgent: boolean;
  focus: TodoKey | null;
  openItems: number;
  selected: string | null;
  onSelect: (stepId: string | null) => void;
  onStepsChanged: (updater: (prev: WorkStep[]) => WorkStep[]) => void;
  onReload: () => void;
  /** The hours editor for every step, opened from the hours card. */
  hoursOpen: boolean;
  onHoursOpen: (open: boolean) => void;
}

export function ProcessView({
  view,
  containerId,
  coverage,
  ctx,
  steps,
  primitives,
  canEdit,
  canOpenHireNeed,
  canRegisterAgent,
  focus,
  openItems,
  selected,
  onSelect,
  onStepsChanged,
  onReload,
  hoursOpen,
  onHoursOpen,
}: ProcessViewProps) {
  const t = useTranslations("coverage");
  const tc = useTranslations("common");
  const wide = useWide();
  const capabilityLabel = useCapabilityLabel(primitives);
  const [skillStep, setSkillStep] = useState<CoverageStep | null>(null);
  const [hireStep, setHireStep] = useState<CoverageStep | null>(null);
  const [assign, setAssign] = useState<{ row: CoverageStep; field: AssigneeField } | null>(null);
  const [groundsOf, setGroundsOf] = useState<{ people: CoverageHuman[]; count: number } | null>(null);
  const [hoursStep, setHoursStep] = useState<string | null>(null);
  // HRP-863: fetched on the first open of the AI role menu, not with the page.
  const [packs, setPacks] = useState<AgentPack[] | null>(null);
  const loadPacks = useCallback(() => {
    if (packs === null)
      void workApi
        .listPacks()
        .then(setPacks)
        .catch(() => toast.error(tc("loadFailed")));
  }, [packs, tc]);

  const saved = useCallback(
    (step: WorkStep) => {
      onStepsChanged((prev) => prev.map((s) => (s.id === step.id ? step : s)));
      onReload();
    },
    [onStepsChanged, onReload],
  );
  const override = useCallback(
    async (stepId: string, patch: StepPatch) => {
      try {
        saved(await workApi.updateStep(stepId, patch));
      } catch (err) {
        toast.error(err instanceof Error ? err.message : t("saveFailed"));
      }
    },
    [saved, t],
  );

  const row = coverage.steps.find((s) => s.step_id === selected) ?? null;
  // Closing gives the keyboard back to the step it came from.
  const close = () => {
    onSelect(null);
    const card = selected && document.querySelector<HTMLElement>(`[data-testid="coverage-match-row-${selected}"]`);
    if (card) window.requestAnimationFrame(() => card.focus());
  };
  // Every step whose hours count: all but the ones not classified yet.
  const counted = useMemo(
    () => new Set(coverage.steps.filter((s) => s.verdict !== "unclassified").map((s) => s.step_id)),
    [coverage],
  );
  const hoursSteps = steps.filter((s) => (hoursStep ? s.id === hoursStep : counted.has(s.id)));

  const panel = row && (
    <StepPanel
      key={row.step_id}
      row={row}
      ctx={ctx}
      canEdit={canEdit}
      canOpenHireNeed={canOpenHireNeed}
      canRegisterAgent={canRegisterAgent}
      capabilityLabel={capabilityLabel}
      packs={packs}
      onLoadPacks={loadPacks}
      onClose={close}
      onSkill={() => setSkillStep(row)}
      onHire={() => setHireStep(row)}
      onAssign={(field) => setAssign({ row, field })}
      onGrounds={(people, count) => setGroundsOf({ people, count })}
      onEditHours={() => setHoursStep(row.step_id)}
      onOverride={(patch) => void override(row.step_id, patch)}
      onSaved={saved}
      onChanged={onReload}
    />
  );

  return (
    <div className="flex items-start gap-5">
      <div className="min-w-0 flex-1">
        {view === "map" ? (
          <ProcessMap coverage={coverage} ctx={ctx} focus={focus} selected={selected} onSelect={onSelect} />
        ) : (
          <ProcessTable
            coverage={coverage}
            ctx={ctx}
            focus={focus}
            selected={selected}
            openItems={openItems}
            onSelect={onSelect}
          />
        )}
      </div>
      {wide && panel && (
        <aside
          className="sticky top-4 max-h-[calc(100vh-2rem)] w-[380px] shrink-0 overflow-y-auto rounded-xl border bg-card"
          aria-label={t("panelAria", { title: row.title })}
        >
          {panel}
        </aside>
      )}
      {!wide && (
        <Sheet open={!!panel} onOpenChange={(open) => !open && onSelect(null)}>
          <SheetContent className="w-full overflow-y-auto p-0 sm:max-w-md">
            <SheetTitle className="sr-only">{row?.title ?? ""}</SheetTitle>
            {panel}
          </SheetContent>
        </Sheet>
      )}

      {(hoursOpen || hoursStep) && (
        <HoursEditor
          steps={hoursSteps}
          coverage={coverage}
          t={t}
          onClose={() => {
            setHoursStep(null);
            onHoursOpen(false);
          }}
          onSaved={(updated, keepOpen) => {
            onStepsChanged((prev) => prev.map((s) => updated.get(s.id) ?? s));
            if (!keepOpen) {
              setHoursStep(null);
              onHoursOpen(false);
            }
            onReload();
          }}
        />
      )}

      {assign && (
        <AssignPersonDialog
          containerId={containerId}
          stepId={assign.row.step_id}
          field={assign.field}
          // The stored ids, not the coverage row: the row may lag behind an
          // edit on the Steps tab, and an assignment must stay removable.
          currentIds={currentAssignees(steps.find((s) => s.id === assign.row.step_id), assign.field)}
          suggestedIds={
            assign.field === "executor_employee_ids" && !assign.row.executors.length
              ? (assign.row.candidates?.length ? assign.row.candidates : [suggestionOf(assign.row)])
                  .filter((p): p is CoverageHuman => !!p)
                  .map((p) => p.employee_id)
              : undefined
          }
          onClose={() => setAssign(null)}
          onSaved={saved}
        />
      )}

      {groundsOf && (
        <MatchGroundsDrawer
          people={groundsOf.people}
          count={groundsOf.count}
          capabilityLabel={capabilityLabel}
          onClose={() => setGroundsOf(null)}
        />
      )}

      {hireStep && (
        <HireFromStepDialog
          containerId={containerId}
          step={{ id: hireStep.step_id, title: hireStep.title }}
          onClose={() => setHireStep(null)}
          onCreated={onReload}
        />
      )}

      {skillStep && (
        <SkillDialog
          // The one-generation-per-open ref inside is only correct while
          // each step gets its own instance.
          key={skillStep.step_id}
          step={skillStep}
          canEdit={canEdit}
          onClose={() => setSkillStep(null)}
          onChanged={onReload}
        />
      )}
    </div>
  );
}

/** The ids a step names in `field`, as stored. */
function currentAssignees(step: WorkStep | undefined, field: AssigneeField): string[] {
  if (!step) return [];
  if (field === "executor_employee_ids") return step.executor_employee_ids;
  return step.accountable_employee_id ? [step.accountable_employee_id] : [];
}
