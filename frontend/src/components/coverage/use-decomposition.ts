"use client";

// HRP-1398: the breakdown run of a process - following a run in progress,
// starting one, applying or discarding its draft. Taken out of the process
// page as it was; the page keeps the session it reads with everything else
// (`load`) and draws the banner and the two confirmations from what this
// returns.

import { useEffect, useRef, useState } from "react";
import { useTranslations } from "next-intl";
import { toast } from "sonner";

import { newClientId } from "@/lib/utils";
import { ApiError } from "@/lib/api";
import {
  APPLY_WOULD_DISCARD,
  type DecompositionSession,
  type WorkContainer,
  type WorkStep,
  isSessionRunning,
  workApi,
} from "@/lib/api/work";

const POLL_INTERVAL_MS = 5_000;

export function useDecomposition({
  id,
  session,
  setSession,
  stepCount,
  canEdit,
  generationCost,
  load,
  onApplied,
}: {
  id: string;
  /** The process's last run, as the page read it. */
  session: DecompositionSession | null;
  setSession: (session: DecompositionSession | null) => void;
  /** The steps the process has now: what a new breakdown would replace. */
  stepCount: number;
  canEdit: boolean;
  /** What a run costs; null where nothing is charged. */
  generationCost: number | null;
  /** The page's whole read. */
  load: () => Promise<void>;
  /** The draft became the steps: the process, its steps and its last run,
   * read again. */
  onApplied: (container: WorkContainer, steps: WorkStep[], latest: DecompositionSession | null) => void;
}) {
  const t = useTranslations("coverage");
  const [busy, setBusy] = useState(false);
  const [confirmGenerate, setConfirmGenerate] = useState(false);
  // M3: the apply came back 409 - the draft would throw away steps that
  // carry a generated instruction or the company's edits.
  const [confirmForceApply, setConfirmForceApply] = useState(false);
  // HRP-1295: what it would replace - that work (`detail.work`; an older
  // backend does not say, so it counts as yes) and the steps with run
  // reports (`detail.run_steps`).
  const [discard, setDiscard] = useState({ work: true, runSteps: 0 });
  // One key per session: a retried Apply must not create the steps twice.
  const applyKeys = useRef<Map<string, string>>(new Map());
  // W6 (§5.5): the first generation applies itself, once per session.
  const autoApplied = useRef<string | null>(null);

  // The banner follows the run by polling: WS delivery is best-effort. A
  // run that ends elsewhere (another admin applied or cancelled it) is
  // followed by a full reload so the steps match the record.
  const sessionId = session?.id;
  const sessionStatus = session?.status;
  useEffect(() => {
    if (!sessionId || !sessionStatus || !["pending", "running"].includes(sessionStatus)) {
      return;
    }
    let stale = false;
    const timer = window.setInterval(async () => {
      try {
        const next = await workApi.latestDecomposition(id);
        if (stale) return;
        setSession(next);
        if (next && !isSessionRunning(next) && next.status !== "ready") void load();
      } catch {
        // keep the last snapshot; the next tick retries
      }
    }, POLL_INTERVAL_MS);
    return () => {
      stale = true;
      window.clearInterval(timer);
    };
  }, [id, sessionId, sessionStatus, load, setSession]);

  // §5.5: on the first generation there is nothing to replace, so the
  // Apply gate is a question with one answer: it applies itself. The gate
  // survives only on a regeneration, where the steps are about to go.
  const readyId = session?.status === "ready" ? session.id : null;
  useEffect(() => {
    if (readyId === null) return;
    // Decided once, when the run becomes ready - not re-evaluated as the
    // step list changes, or deleting the last step would apply a draft
    // behind the user.
    if (autoApplied.current === readyId) return;
    autoApplied.current = readyId;
    if (stepCount > 0 || !canEdit) return;
    void applyGeneration();
    // ``applyGeneration`` is re-created on every render; the ref above
    // already makes this fire once per session.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [readyId, stepCount, canEdit]);

  async function generate() {
    setConfirmGenerate(false);
    setBusy(true);
    try {
      setSession(await workApi.startDecomposition(id));
    } catch (err) {
      toast.error(err instanceof Error ? err.message : t("saveFailed"));
    } finally {
      setBusy(false);
    }
  }

  /** Asks first when steps would be replaced or the run costs credits -
   * the price is said there and nowhere else on the screen. */
  function askToGenerate() {
    if (stepCount > 0 || generationCost !== null) setConfirmGenerate(true);
    else void generate();
  }

  async function applyGeneration(force = false) {
    if (!session) return;
    setBusy(true);
    try {
      let key = applyKeys.current.get(session.id);
      if (!key) {
        key = newClientId();
        applyKeys.current.set(session.id, key);
      }
      await workApi.applyDecomposition(session.id, key, force);
      const [c, s, latest] = await Promise.all([
        workApi.getContainer(id),
        workApi.listSteps(id),
        workApi.latestDecomposition(id),
      ]);
      onApplied(c, s, latest);
      setConfirmForceApply(false);
      toast.success(t("appliedToast", { count: s.length }));
    } catch (err) {
      // Not an error to report: the steps about to be lost are worth a
      // question, and the answer comes back as ``force``.
      if (err instanceof ApiError && err.code === APPLY_WOULD_DISCARD) {
        const detail = err.detail as { run_steps?: unknown; work?: unknown } | null;
        setDiscard({
          work: typeof detail?.work === "boolean" ? detail.work : true,
          runSteps: typeof detail?.run_steps === "number" ? detail.run_steps : 0,
        });
        setConfirmForceApply(true);
      } else {
        toast.error(err instanceof Error ? err.message : t("saveFailed"));
      }
    } finally {
      setBusy(false);
    }
  }

  async function discardGeneration() {
    if (!session) return;
    setBusy(true);
    try {
      setSession(await workApi.cancelDecomposition(session.id));
    } catch (err) {
      toast.error(err instanceof Error ? err.message : t("saveFailed"));
    } finally {
      setBusy(false);
    }
  }

  return {
    busy,
    setBusy,
    confirmGenerate,
    setConfirmGenerate,
    confirmForceApply,
    setConfirmForceApply,
    discard,
    generate,
    askToGenerate,
    applyGeneration,
    discardGeneration,
  };
}
