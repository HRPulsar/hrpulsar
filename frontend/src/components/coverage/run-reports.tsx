"use client";

// HRP-1295: a bot's run reports on a step, in the panel's bot part - the
// key that lets the bot report (shown once, in a window), then what it
// reported in 30 days against the step's plan. The numbers are the
// backend's (`row.runs`); this lays them out. The key is the bot's, shared
// by every process it works in, so only who manages the bots connects,
// rotates or revokes it; everyone else reads the state.

import { useRef, useState } from "react";
import { useLocale, useTranslations } from "next-intl";
import { toast } from "sonner";
import { Copy } from "lucide-react";

import { ConfirmDialog } from "@/components/confirm-dialog";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import type { Lane } from "@/components/coverage/process-lanes";
import { API_BASE } from "@/lib/api-base";
import { type CoverageStep, RUN_STATUSES, type RunStatus, workApi } from "@/lib/api/work";

/** Where the bot keeps the key - the name the instruction uses
 * (`work/runs_service.py::RUN_KEY_VARIABLE`). */
const KEY_VARIABLE = "HRPULSAR_RUN_KEY";

const STATUS_KEY: Record<RunStatus, string> = {
  done: "runsDone",
  handed_over: "runsHandedOver",
  escalated: "runsEscalated",
  failed: "runsFailed",
};

type Translate = ReturnType<typeof useTranslations>;

/** "2d ago" in the notification bell's words. */
function ago(tc: Translate, iso: string): string {
  const mins = Math.floor((Date.now() - new Date(iso).getTime()) / 60_000);
  if (mins < 1) return tc("justNow");
  if (mins < 60) return tc("minutesAgo", { count: mins });
  if (mins < 24 * 60) return tc("hoursAgo", { count: Math.floor(mins / 60) });
  return tc("daysAgo", { count: Math.floor(mins / (24 * 60)) });
}

export function RunReports({
  row,
  lane,
  canEdit,
  canRegisterAgent,
  onChanged,
}: {
  row: CoverageStep;
  lane: Lane;
  /** Edits the process: downloads the instruction into the bot's runner. */
  canEdit: boolean;
  /** Edit and manage the section: the bot's key is theirs to hand out. */
  canRegisterAgent: boolean;
  /** The key changed: the coverage says `reporting` anew. */
  onChanged: () => void;
}) {
  const t = useTranslations("coverage");
  const tc = useTranslations("common");
  const locale = useLocale();
  const [key, setKey] = useState<string | null>(null);
  const [confirm, setConfirm] = useState<"rotate" | "revoke" | null>(null);
  const [busy, setBusy] = useState(false);
  const agentId = row.agent?.agent_id;
  const reporting = row.agent?.reporting ?? false;
  const runs = row.runs ?? null;
  const id = row.step_id;

  async function act(action: () => Promise<void>) {
    setBusy(true);
    try {
      await action();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : t("saveFailed"));
    } finally {
      setBusy(false);
    }
  }
  // The page reloads once the key's window closes: a reload that failed
  // first would take the panel, and the only copy of the key, with it.
  const issue = () =>
    act(async () => {
      setKey((await workApi.issueRunKey(agentId!)).key);
    });
  const revoke = () =>
    act(async () => {
      await workApi.revokeRunKey(agentId!);
      onChanged();
    });
  // Only an instruction already made has to be fetched again.
  const downloadAgain = row.skill_status === "ready";

  const plan = runs?.plan_30d ?? null;
  const status = runs
    ? [
        t("runsCount", { count: runs.count_30d }),
        plan !== null && t("runsPlan", { plan: plan.toLocaleString(locale, { maximumFractionDigits: plan < 10 ? 1 : 0 }) }),
        t("runsLast", { when: ago(tc, runs.last_at) }),
      ]
        .filter(Boolean)
        .join(" · ")
    : t(reporting ? "runsWaiting" : "runsNotConnected");
  // Every status, but only when some run did not go well.
  const byStatus =
    runs && runs.by_status_30d.escalated + runs.by_status_30d.failed > 0
      ? RUN_STATUSES.filter((s) => runs.by_status_30d[s] > 0)
          .map((s) => t(STATUS_KEY[s], { count: runs.by_status_30d[s] }))
          .join(" · ")
      : null;

  return (
    <div className="mt-3 border-t border-dashed pt-3" data-testid={`coverage-runs-${id}`} data-reporting={reporting}>
      <div className="flex items-start justify-between gap-3">
        <div className="min-w-0 space-y-0.5">
          <p className="font-semibold">{t("runsTitle")}</p>
          <p className="text-xs text-muted-foreground" data-testid={`coverage-runs-status-${id}`}>
            {status}
          </p>
          {/* Runs from before: the bot reports no more. */}
          {runs && !reporting && <p className="text-xs text-muted-foreground">{t("runsNotConnected")}</p>}
          {byStatus && (
            <p className="text-xs text-muted-foreground" data-testid={`coverage-runs-by-status-${id}`}>
              {byStatus}
            </p>
          )}
          {runs && runs.reported_by.length > 0 && (
            <p className="text-xs text-muted-foreground">{t("runsReportedBy", { names: runs.reported_by.join(", ") })}</p>
          )}
          {runs?.silent && (
            <p className="text-xs text-orange-700 dark:text-orange-400" data-testid={`coverage-runs-silent-${id}`}>
              {t("runsSilent")}
            </p>
          )}
          {reporting && !runs && canEdit && downloadAgain && (
            <p className="text-xs text-muted-foreground">{t("runsDownloadAgain")}</p>
          )}
          {/* Under the state, not beside it: the runs line keeps the width. */}
          {canRegisterAgent && agentId && reporting && (
            <p className="flex gap-3 pt-1 text-xs">
              {(["rotate", "revoke"] as const).map((action) => (
                <button
                  key={action}
                  type="button"
                  className="text-indigo-700 underline-offset-4 hover:underline disabled:opacity-50 dark:text-indigo-300"
                  disabled={busy}
                  onClick={() => setConfirm(action)}
                  data-testid={`coverage-btn-runs-${action}-${id}`}
                >
                  {t(action === "rotate" ? "runsRotate" : "runsRevoke")}
                </button>
              ))}
            </p>
          )}
        </div>
        {canRegisterAgent && agentId && !reporting && (
          <Button size="sm" variant="outline" disabled={busy} onClick={() => void issue()} data-testid={`coverage-btn-runs-connect-${id}`}>
            {t("runsConnect")}
          </Button>
        )}
      </div>

      <ConfirmDialog
        open={confirm !== null}
        onOpenChange={(open) => !open && setConfirm(null)}
        title={t(confirm === "revoke" ? "runsRevokeTitle" : "runsRotateTitle")}
        description={t(confirm === "revoke" ? "runsRevokeText" : "runsRotateText")}
        confirmLabel={t(confirm === "revoke" ? "runsRevoke" : "runsRotate")}
        loading={busy}
        onConfirm={async () => {
          const rotate = confirm === "rotate";
          setConfirm(null);
          await (rotate ? issue() : revoke());
        }}
        confirmTestId={`coverage-runs-${confirm ?? "rotate"}-confirm`}
      />

      {key && (
        <KeyDialog
          runKey={key}
          botName={row.agent?.agent_name ?? ""}
          stepId={id}
          // What a draft step's bot sends is a draft gone to its checker.
          status={lane === "review" ? "handed_over" : "done"}
          downloadAgain={downloadAgain}
          onClose={() => {
            setKey(null);
            onChanged();
          }}
        />
      )}
    </div>
  );
}

/** The key, once: closed, it is not shown again - a new one is a rotation. */
function KeyDialog({
  runKey,
  botName,
  stepId,
  status,
  downloadAgain,
  onClose,
}: {
  runKey: string;
  botName: string;
  stepId: string;
  status: RunStatus;
  /** The step's instruction is ready: fetched again, it asks for reports. */
  downloadAgain: boolean;
  onClose: () => void;
}) {
  const t = useTranslations("coverage");
  const keyText = useRef<HTMLElement>(null);
  const url = new URL(`${API_BASE}/v1/runs`, window.location.origin).href;
  const example = [
    `curl -X POST ${url} \\`,
    `  -H "X-API-Key: $${KEY_VARIABLE}" \\`,
    `  -H "Content-Type: application/json" \\`,
    `  -d '${JSON.stringify({ runs: [{ step_id: stepId, status, count: 1 }] })}'`,
  ].join("\n");
  async function copy() {
    try {
      await navigator.clipboard.writeText(runKey);
      toast.success(t("runsKeyCopied"));
    } catch {
      // No Clipboard API (plain http - the self-hosted default - or a
      // denied permission): the key is selected and copied the old way,
      // as public-check/share-buttons.tsx does - or left selected for a
      // copy by hand.
      const selection = window.getSelection();
      if (keyText.current && selection) {
        const range = document.createRange();
        range.selectNodeContents(keyText.current);
        selection.removeAllRanges();
        selection.addRange(range);
      }
      let copied = false;
      try {
        copied = document.execCommand("copy");
      } catch {
        // Some browsers throw instead of returning false.
      }
      if (copied) toast.success(t("runsKeyCopied"));
      else toast.error(t("runsKeyCopyFailed"));
    }
  }

  return (
    // A stray click outside would lose the key: Done, × or Esc close it.
    <Dialog open disablePointerDismissal onOpenChange={(open) => !open && onClose()}>
      <DialogContent className="sm:max-w-lg" data-testid="coverage-runs-key-dialog">
        <DialogHeader>
          <DialogTitle>{t("runsKeyTitle", { name: botName })}</DialogTitle>
        </DialogHeader>
        <p className="text-sm font-medium text-orange-700 dark:text-orange-400">{t("runsKeyOnce")}</p>
        <div className="flex items-center gap-2">
          <code
            ref={keyText}
            className="min-w-0 flex-1 break-all rounded-md border bg-muted px-3 py-2 font-mono text-sm"
            data-testid="coverage-runs-key"
          >
            {runKey}
          </code>
          <Button size="sm" variant="outline" onClick={() => void copy()} data-testid="coverage-runs-key-copy">
            <Copy className="size-4" />
            {t("runsKeyCopy")}
          </Button>
        </div>
        <p className="text-sm text-muted-foreground">{t("runsKeyHow", { variable: KEY_VARIABLE })}</p>
        <pre className="whitespace-pre-wrap break-all rounded-md bg-muted p-3 text-xs" data-testid="coverage-runs-key-example">
          {example}
        </pre>
        {downloadAgain && <p className="text-sm text-muted-foreground">{t("runsDownloadAgain")}</p>}
        <DialogFooter>
          <Button onClick={onClose} data-testid="coverage-runs-key-done">
            {t("runsKeyDone")}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
