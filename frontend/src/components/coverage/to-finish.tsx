"use client";

// HRP-1280: what is left before the process runs, in four items - the To do
// tab and the "What's next" popup, folded into one block next to the hours.
// A click on an item lights its steps on the map or the table; a second
// click turns it off. All the missing bot instructions are created here at
// once, behind one confirmation with the total price, and the bot kit
// downloads here once one instruction is ready.

import { useState } from "react";
import { useTranslations } from "next-intl";
import { toast } from "sonner";
import { Check, Download, FileText } from "lucide-react";

import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/confirm-dialog";
import { useProcess } from "@/components/coverage/process-context";
import { type FinishItem, TODO_LABEL } from "@/components/coverage/process-lanes";
import { useCostConfirmation } from "@/hooks/use-cost-confirmation";
import { ApiError, isCreditLimitResponse } from "@/lib/api";
import { SKILL_ACTION, type TodoKey, workApi } from "@/lib/api/work";

export const BUNDLE_FILE_NAME = "agent-skills.zip";

export function ToFinish({
  items,
  focus,
  onFocus,
  readyInstructions,
  pendingInstructions = [],
}: {
  items: FinishItem[];
  focus: TodoKey | null;
  onFocus: (key: TodoKey | null) => void;
  /** Bot instructions already written - the kit has something in it. */
  readyInstructions: number;
  /** The steps whose instruction can be started now (not being written);
   * empty for a reader. */
  pendingInstructions?: string[];
}) {
  const t = useTranslations("coverage");
  // HRP-1286: an archived process asks for nothing - the list reads as what
  // was left undone. `reload`: instructions were queued - the page re-reads
  // the coverage.
  const { containerId, archived, reload } = useProcess();
  const [downloading, setDownloading] = useState(false);
  const [confirmAll, setConfirmAll] = useState(false);
  const [creating, setCreating] = useState(false);
  // The unit price, so the confirmation names the total before N charges.
  const { cost } = useCostConfirmation(SKILL_ACTION);
  const open = items.filter((i) => i.stepIds.length > 0);
  const count = pendingInstructions.length;

  async function createAll() {
    setConfirmAll(false);
    setCreating(true);
    let queued = 0;
    let refused = 0;
    let lastError: string | null = null;
    // Each POST only queues a task. One step the server refuses must not
    // abandon the ones behind it - except out of credits (402, or the demo's
    // 429 quota): every request after it is a sure refusal.
    for (const stepId of pendingInstructions) {
      try {
        await workApi.generateSkill(stepId);
        queued += 1;
      } catch (err) {
        refused += 1;
        lastError = err instanceof Error ? err.message : t("saveFailed");
        if (err instanceof ApiError && isCreditLimitResponse(err.status, { code: err.code })) break;
      }
    }
    if (queued > 0) toast.success(t("createAllQueued", { count: queued }));
    if (refused > 0)
      toast.error(t("createAllFailed", { failed: refused, total: queued + refused, reason: lastError ?? "" }));
    setCreating(false);
    reload();
  }

  async function download() {
    setDownloading(true);
    try {
      const blob = await workApi.downloadAgentBundle(containerId);
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = BUNDLE_FILE_NAME;
      a.click();
      URL.revokeObjectURL(url);
    } catch (err) {
      toast.error(err instanceof Error ? err.message : t("saveFailed"));
    } finally {
      setDownloading(false);
    }
  }

  return (
    <section className="flex flex-col rounded-xl border bg-card p-4" data-testid="coverage-to-finish" data-open={open.length}>
      {/* The hint drops under the title where the two do not fit one line. */}
      <header className="flex flex-wrap items-baseline justify-between gap-x-3 gap-y-0.5">
        <h2 className="font-semibold">{t(archived ? "toFinishTitleArchived" : "toFinishTitle")}</h2>
        {open.length > 0 && <span className="text-xs text-muted-foreground">{t("toFinishHint")}</span>}
      </header>
      {open.length === 0 && (
        <p className="mt-2 text-sm text-muted-foreground" data-testid="coverage-to-finish-done">
          {t("toFinishAllDone")}
        </p>
      )}
      <ul className="mt-2 flex flex-col gap-1">
        {items.map((item) => {
          const count = item.stepIds.length;
          const done = count === 0;
          const on = focus === item.key;
          return (
            <li key={item.key}>
              <button
                type="button"
                disabled={done}
                aria-pressed={on}
                onClick={() => onFocus(on ? null : item.key)}
                className={`flex w-full items-center gap-2.5 rounded-lg border px-2.5 py-2 text-left text-sm transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring ${
                  on ? "border-foreground bg-muted" : "border-transparent hover:bg-muted/60"
                } disabled:cursor-default disabled:hover:bg-transparent`}
                data-testid={`coverage-to-finish-${item.key}`}
                data-count={count}
              >
                <span
                  className={`flex size-[18px] shrink-0 items-center justify-center rounded-[5px] border-[1.5px] ${
                    done ? "border-indigo-600 bg-indigo-600 text-white" : "border-slate-300 dark:border-slate-600"
                  }`}
                  aria-hidden="true"
                >
                  {done && <Check className="size-3" strokeWidth={3} />}
                </span>
                <span className={`flex-1 ${done ? "text-muted-foreground line-through" : ""}`}>{t(TODO_LABEL[item.key])}</span>
                {!done && (
                  <span className="text-xs text-muted-foreground tabular-nums">
                    {item.key === "bots"
                      ? t("toFinishRoles", { count: item.roles })
                      : t("toFinishSteps", { count })}
                  </span>
                )}
              </button>
            </li>
          );
        })}
      </ul>
      {count > 0 && (
        <Button
          size="sm"
          className="mt-3 w-full"
          disabled={creating}
          onClick={() => setConfirmAll(true)}
          data-testid="coverage-to-finish-create-all"
        >
          <FileText className="size-4" />
          {t("createAll", { count })}
        </Button>
      )}
      <Button
        variant="outline"
        size="sm"
        // HRP-1331: the long label wraps inside the button (ru) instead of
        // running into its border.
        className={`h-auto min-h-8 w-full whitespace-normal py-1.5 ${count > 0 ? "mt-2" : "mt-3"}`}
        disabled={readyInstructions === 0 || downloading}
        onClick={download}
        data-testid="coverage-guide-download"
      >
        <Download className="size-4" />
        {readyInstructions === 0 ? t("botKitAfterFirst") : t("botKitDownload")}
      </Button>
      <ConfirmDialog
        open={confirmAll}
        onOpenChange={setConfirmAll}
        title={t("createAll", { count })}
        description={
          cost === null
            ? t("createAllConfirm", { count })
            : `${t("createAllConfirm", { count })} ${t("costNote", { cost: cost * count })}`
        }
        onConfirm={() => void createAll()}
        confirmLabel={t("createAll", { count })}
        confirmVariant="default"
        confirmTestId="coverage-to-finish-create-all-confirm"
      />
    </section>
  );
}
