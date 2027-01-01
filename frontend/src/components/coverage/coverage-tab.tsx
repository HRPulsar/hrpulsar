"use client";

// HRP-760 / HRP-1280: the coverage of a process - loaded once for the page
// (`useCoverage`), shown as the hours card and To finish above the tabs and
// as the Map or the Table under them (`ProcessView`). Both views open one
// step panel, which holds every action on a step; the dialogs it opens -
// assign, hire, bot instruction, hours, match grounds - live here.

import { type ReactNode, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { useTranslations } from "next-intl";
import { toast } from "sonner";

import { type AssigneeField, AssignPersonDialog } from "@/components/coverage/assign-person-dialog";
import { useCapabilityLabel } from "@/components/coverage/capability-label";
import { HireFromStepDialog } from "@/components/coverage/hire-from-step-dialog";
import { HoursEditor } from "@/components/coverage/hours-editor";
import { MatchGroundsDrawer } from "@/components/coverage/match-grounds-drawer";
import { useProcess } from "@/components/coverage/process-context";
import { ProcessMap } from "@/components/coverage/process-map";
import { suggestionOf } from "@/components/coverage/process-lanes";
import { ProcessTable } from "@/components/coverage/process-table";
import { SkillDialog } from "@/components/coverage/skill-dialog";
import { StepPanel } from "@/components/coverage/step-panel";
import { type SkillWatch, useFollowSkills } from "@/components/coverage/use-skill-watch";
import { useAuth } from "@/context/auth-context";
import { usePermissions } from "@/hooks/use-permissions";
import {
  type AgentPack,
  type Coverage,
  type CoverageHuman,
  type CoverageStep,
  type Primitive,
  type TodoKey,
  type WorkStep,
  workApi,
} from "@/lib/api/work";

const MAPPING_POLL_MS = 10_000;
const MAPPING_POLL_LIMIT = 30;
const SECTION_ASKS = 3;

/** The coverage of a process and its reload, with the polls that keep it
 * fresh: the competence mapping in a worker, and the bot instructions
 * being written (HRP-1192). `onRead` hears of every reading that reached the
 * page (`StepChanges.rowsRead`). */
export function useCoverage(containerId: string, skillWatch?: SkillWatch, onRead?: () => void) {
  const [coverage, setCoverage] = useState<Coverage | null>(null);
  const [failed, setFailed] = useState(false);
  // HRP-1417: a poll sent before a save answers with the rows from before it.
  // Past the save's own reading (`load`), which is on its way, such an answer
  // is dropped: a button waiting for its step's new row must not take it for
  // that one and offer the paid change again.
  const loads = useRef(0);
  const read = useCallback(async () => {
    const at = loads.current;
    try {
      const next = await workApi.getCoverage(containerId);
      if (at !== loads.current) return;
      setCoverage(next);
      setFailed(false);
      onRead?.();
    } catch {
      if (at === loads.current) setFailed(true);
    }
  }, [containerId, onRead]);
  const load = useCallback(() => {
    loads.current += 1;
    return read();
  }, [read]);

  useEffect(() => {
    // The state writes happen after the await, not in the effect body.
    // eslint-disable-next-line react-hooks/set-state-in-effect
    void load();
  }, [load]);

  useFollowSkills(skillWatch, coverage?.steps, read);

  // HRP-1363: `/auth/me` opens Bot skills with the first skill the reader may
  // open, and that one may have just been made here. A step names no skill to
  // a reader the matrix closes the section to, and one answer is enough. An
  // account that could not be read is asked for again with the next reading
  // of the coverage, `SECTION_ASKS` times in all.
  const { refresh } = useAuth();
  const { canViewSection } = usePermissions();
  const sectionAsks = useRef({ left: SECTION_ASKS, waiting: false });
  const sectionMissing =
    !!coverage?.steps.some((s) => s.bot_skill_id) && !canViewSection("bot-skills");
  useEffect(() => {
    const asks = sectionAsks.current;
    if (!sectionMissing || asks.waiting || asks.left === 0) return;
    asks.waiting = true;
    void refresh().then((answered) => {
      asks.waiting = false;
      asks.left = answered ? 0 : asks.left - 1;
    });
  }, [coverage, sectionMissing, refresh]);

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
      void read();
    }, MAPPING_POLL_MS);
    return () => {
      window.clearInterval(timer);
      setPollExhausted(false);
    };
  }, [mappingPending, read]);

  return { coverage, failed, load, refining: mappingPending && !pollExhausted };
}

/** HRP-1288: brings the first step a To finish item lights into the middle
 * of the screen - at once for a reader who asked for less motion - and
 * leaves the page alone when that step is on screen already: inside the
 * part of the page that scrolls (`main`, under the app's header), or the
 * window without one. */
export function scrollToFirstLit(root: ParentNode, focus: TodoKey, reduced: boolean): boolean {
  const lit = root.querySelector<HTMLElement>(`[data-todo~="${focus}"]`);
  if (!lit) return false;
  const { top, bottom } = lit.getBoundingClientRect();
  const view = lit.closest("main")?.getBoundingClientRect() ?? { top: 0, bottom: window.innerHeight };
  if (top >= view.top && bottom <= view.bottom) return false;
  lit.scrollIntoView({ block: "center", behavior: reduced ? "auto" : "smooth" });
  return true;
}

/** Where Esc is the field's: what takes typed text, or an open list or menu.
 * A tick box, a radio or a button input holds nothing to leave. */
const TEXT_INPUTS = ["text", "search", "email", "number", "url", "tel", "password", "date", "datetime-local", "month", "time", "week"];
const FIELDS = [
  "input:not([type])",
  ...TEXT_INPUTS.map((type) => `input[type='${type}']`),
  "textarea",
  "select",
  "[contenteditable='']",
  "[contenteditable='true']",
  "[role='listbox']",
  "[role='menu']",
].join(", ");

/** HRP-1294: an Esc that closes the step panel. Not one a field keeps - a
 * text box, an editable block, an open list or menu - nor one something
 * over the panel already took (a dialog, a menu, a drag it cancels). */
export function escClosesPanel(e: KeyboardEvent): boolean {
  if (e.key !== "Escape" || e.defaultPrevented) return false;
  const target = e.target instanceof Element ? e.target : null;
  return !target?.closest(FIELDS);
}

interface ProcessViewProps {
  view: "map" | "table";
  coverage: Coverage;
  steps: WorkStep[];
  primitives: Primitive[];
  focus: TodoKey | null;
  openItems: number;
  selected: string | null;
  onSelect: (stepId: string | null) => void;
  /** The hours editor for every step, opened from the hours card. */
  hoursOpen: boolean;
  onHoursOpen: (open: boolean) => void;
  /** HRP-1417: said over the view - in the open panel, which holds the
   * controls it is about and covers the view on a phone. */
  notice?: ReactNode;
}

export function ProcessView({
  view,
  coverage,
  steps,
  primitives,
  focus,
  openItems,
  selected,
  onSelect,
  hoursOpen,
  onHoursOpen,
  notice,
}: ProcessViewProps) {
  const t = useTranslations("coverage");
  const tc = useTranslations("common");
  const { containerId, reload } = useProcess();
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

  // HRP-1288: an item turned on, or the other view opened with it on, takes
  // the reader to its steps.
  const viewRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (focus && viewRef.current)
      scrollToFirstLit(
        viewRef.current,
        focus,
        window.matchMedia?.("(prefers-reduced-motion: reduce)").matches ?? false,
      );
  }, [focus, view]);

  const row = coverage.steps.find((s) => s.step_id === selected) ?? null;
  // Closing gives the keyboard back to the step it came from.
  const close = useCallback(() => {
    onSelect(null);
    const card = selected && document.querySelector<HTMLElement>(`[data-testid="coverage-match-row-${selected}"]`);
    if (card) window.requestAnimationFrame(() => card.focus());
  }, [onSelect, selected]);
  // HRP-1294: the panel blocks nothing, so Esc closes it from anywhere. On
  // the window, after the document: a menu or a dialog over the panel and a
  // card's keyboard drag (dnd-kit) take their Esc there first.
  const open = row !== null;
  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => {
      if (escClosesPanel(e)) close();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open, close]);
  // It starts where the page's content does - under the app's header and
  // any banner over it, which can come and go (an AI generation, a demo) -
  // and runs to the bottom of the screen.
  const panelRef = useRef<HTMLElement>(null);
  useLayoutEffect(() => {
    const main = viewRef.current?.closest("main");
    const aside = panelRef.current;
    if (!open || !main || !aside) return;
    const place = () => {
      aside.style.top = `${main.getBoundingClientRect().top}px`;
    };
    place();
    const watch = new ResizeObserver(place);
    watch.observe(main);
    return () => watch.disconnect();
  }, [open]);
  // A click on the open step closes it, like the panel's ×.
  const toggle = (stepId: string | null) => onSelect(stepId === selected ? null : stepId);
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
      notes={steps.find((s) => s.id === row.step_id)?.notes}
      capabilityLabel={capabilityLabel}
      packs={packs}
      bots={coverage.bots}
      steps={coverage.steps}
      stored={steps}
      onLoadPacks={loadPacks}
      onClose={close}
      onSkill={() => setSkillStep(row)}
      onHire={() => setHireStep(row)}
      onAssign={(field) => setAssign({ row, field })}
      onGrounds={(people, count) => setGroundsOf({ people, count })}
      onEditHours={() => setHoursStep(row.step_id)}
    />
  );

  return (
    <div ref={viewRef}>
      {!panel && notice}
      {view === "map" ? (
        <ProcessMap coverage={coverage} focus={focus} selected={selected} onSelect={toggle} />
      ) : (
        <ProcessTable
          coverage={coverage}
          focus={focus}
          selected={selected}
          openItems={openItems}
          onSelect={toggle}
          onOpen={onSelect}
        />
      )}
      {/* HRP-1294: over the view at every width, the view keeps its width and
          stays live under it - no overlay, another step opens in place. */}
      {panel && (
        <aside
          ref={panelRef}
          role="dialog"
          aria-modal="false"
          aria-label={t("panelAria", { title: row.title })}
          className="fixed inset-y-0 right-0 z-40 w-full overflow-y-auto border-l bg-card shadow-xl sm:w-[440px]"
        >
          {notice}
          {panel}
        </aside>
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
              ? (assign.row.candidates.length ? assign.row.candidates : [suggestionOf(assign.row)])
                  .filter((p): p is CoverageHuman => !!p)
                  .map((p) => p.employee_id)
              : undefined
          }
          onClose={() => setAssign(null)}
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
          onCreated={reload}
        />
      )}

      {skillStep && (
        <SkillDialog
          // The one-generation-per-open ref inside is only correct while
          // each step gets its own instance.
          key={skillStep.step_id}
          step={skillStep}
          onClose={() => setSkillStep(null)}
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
