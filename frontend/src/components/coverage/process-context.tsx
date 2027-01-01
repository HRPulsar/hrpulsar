"use client";

// HRP-1398: what every part of the process page knows about the process it
// is drawn for - who may do what, whether it is archived or a demo, and how
// to read it again. The page says it once; a part reads it here instead of
// taking it from the part above and handing it to the one below. And the
// one way a step is saved from the page (`useSaveStep`, `useSaveSteps`).

import { createContext, type ReactNode, useCallback, useContext, useMemo, useRef, useState } from "react";
import { useTranslations } from "next-intl";
import { toast } from "sonner";

import { type StepPatch, type WorkStep, workApi } from "@/lib/api/work";

export interface Process {
  /** The process of the page. */
  containerId: string;
  /** HRP-810: the caller may change the process - not a reader's access, and
   * not an archived process (HRP-1286). */
  canEdit: boolean;
  /** An editor who manages the section and Recruitment: a step is handed to
   * hiring (HRP-830). */
  canOpenHireNeed: boolean;
  /** An editor who manages the section: the bot registry and a bot's run key. */
  canRegisterAgent: boolean;
  /** HRP-1286: the process is archived - what is off says so, not who may edit. */
  archived: boolean;
  /** Reads the coverage again: something the steps show has changed. */
  reload: () => void;
  /** Steps were written: the page's copy takes them as the API answered,
   * and the coverage is read again. */
  stepsSaved: (steps: WorkStep[]) => void;
  /** The changes of its steps under way (`useStepChanges`). */
  changes: StepChanges;
}

interface StepEdit {
  stepId: string;
  patch: StepPatch;
}

/** What is held while the step's code name alone is saved. */
export const codeNameOf = (stepId: string) => `${stepId}:code_name`;

/** What a change holds: the whole step - or, for the code's name, its field
 * alone. The name is saved on leaving the field, so by the very press on the
 * next control: that press must find its control on, and waits its turn. */
const heldBy = ({ stepId, patch }: StepEdit) =>
  Object.keys(patch).join() === "code_name" ? codeNameOf(stepId) : stepId;

export interface StepChanges {
  /** The steps (and `codeNameOf` them) that wait for their change: from the
   * press until it failed, or until their rows are read again after it - a row
   * from before the save would offer the same paid change once more. */
  held: ReadonlySet<string>;
  /** Holds the steps of `edits`. `turn` comes once the changes begun before on
   * any of them are over; `settle` says how many of the edits, from the first,
   * were saved - the rest are let go. */
  begin: (edits: StepEdit[]) => { turn: Promise<unknown>; settle: (saved: number) => void };
  /** The rows on the page were read after every save that is over. */
  rowsRead: () => void;
}

/** HRP-1417: the changes of the process's steps under way, one set for the
 * page: a panel closed and opened again, another view and every window ask the
 * same one. */
export function useStepChanges(): StepChanges {
  const [out, setOut] = useState<{ key: string; saved: boolean }[]>([]);
  // The last change of each step, over or not.
  const last = useRef(new Map<string, Promise<void>>());
  const begin = useCallback((edits: StepEdit[]) => {
    const mine = edits.map((edit) => ({ key: heldBy(edit), saved: false }));
    setOut((prev) => [...prev, ...mine]);
    const turn = Promise.all(edits.map(({ stepId }) => last.current.get(stepId)));
    let over = () => {};
    const done = new Promise<void>((resolve) => (over = resolve));
    for (const { stepId } of edits) last.current.set(stepId, done);
    const settle = (saved: number) => {
      setOut((prev) => [
        ...prev.filter((change) => !mine.includes(change)),
        ...mine.slice(0, saved).map(({ key }) => ({ key, saved: true })),
      ]);
      over();
    };
    return { turn, settle };
  }, []);
  const rowsRead = useCallback(
    () => setOut((prev) => (prev.some((change) => change.saved) ? prev.filter((change) => !change.saved) : prev)),
    [],
  );
  return useMemo(() => ({ held: new Set(out.map(({ key }) => key)), begin, rowsRead }), [out, begin, rowsRead]);
}

const ProcessContext = createContext<Process | null>(null);

export function ProcessProvider({ value, children }: { value: Process; children: ReactNode }) {
  return <ProcessContext.Provider value={value}>{children}</ProcessContext.Provider>;
}

/** The process this part of the page is drawn for. */
export function useProcess(): Process {
  const value = useContext(ProcessContext);
  if (!value) throw new Error("useProcess: no process context - render inside <ProcessProvider>");
  return value;
}

/** The one way steps are PATCHed from the process page: one request each, in
 * turn, stopped by the first that fails. What was saved reaches the page once,
 * at the end (`stepsSaved`) - its copy of the steps and one reading of the
 * coverage. The error is the caller's to show: a series says how far it got.
 * The steps are held meanwhile (`StepChanges`), and a second change of one of
 * them is sent after the first. */
export function useSaveSteps() {
  const {
    stepsSaved,
    changes: { begin },
  } = useProcess();
  const t = useTranslations("coverage");
  return useCallback(
    async (edits: StepEdit[]): Promise<{ saved: WorkStep[]; error: Error | null }> => {
      const { turn, settle } = begin(edits);
      await turn;
      const saved: WorkStep[] = [];
      let error: Error | null = null;
      for (const { stepId, patch } of edits) {
        try {
          saved.push(await workApi.updateStep(stepId, patch));
        } catch (err) {
          error = err instanceof Error ? err : new Error(t("saveFailed"));
          break;
        }
      }
      // Before the page reads the rows again: that reading lets the steps go.
      settle(saved.length);
      if (saved.length > 0) stepsSaved(saved);
      return { saved, error };
    },
    [begin, stepsSaved, t],
  );
}

/** One step saved (`useSaveSteps`), a failure said in a toast. Resolves
 * whether the change landed, for a caller that waits - a lane move
 * (HRP-1287), a window that closes, a button kept off until the step is read
 * again. */
export function useSaveStep() {
  const saveSteps = useSaveSteps();
  return useCallback(
    async (stepId: string, patch: StepPatch) => {
      const { error } = await saveSteps([{ stepId, patch }]);
      if (error) toast.error(error.message);
      return error === null;
    },
    [saveSteps],
  );
}
