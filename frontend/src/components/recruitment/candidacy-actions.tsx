"use client";

// HRP-1322: the short actions on a candidacy - move the stage, save the
// manager's score, hire or reject - in one place for the decisions table,
// the pipeline board and the candidate page. All of them are the existing
// PATCH /recruitment/candidate-vacancies/{cv_id}, and all of them answer
// with the row as the queue shows it, so every caller swaps that row in.

import { useCallback, useState, type FormEvent, type ReactNode } from "react";
import Link from "next/link";
import { useLocale, useTranslations } from "next-intl";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { ApiError, api } from "@/lib/api";
import { BADGE_OUTLINE, resolveBadgeColor } from "@/lib/badge-tones";
import { formatScore } from "@/lib/recruitment-helpers";
import { candidacyEnded } from "./decision-status";
import { cn } from "@/lib/utils";
import type {
  CandidateVacancyEnrichedRow,
  VacancyStage,
} from "@/lib/recruitment-types";

const STAGE_TONE: Record<string, string> = {
  active: BADGE_OUTLINE.blue,
  terminal_positive: BADGE_OUTLINE.emerald,
  terminal_negative: BADGE_OUTLINE.rose,
  terminal_neutral: BADGE_OUTLINE.neutral,
};

/** HRP-357 REDO: active stages are always blue (per-stage colors made the
 * funnel too loud); only terminal stages keep their own color. */
export function stageToneFor(stage: VacancyStage | null | undefined): string {
  if (!stage?.stage_type || stage.stage_type === "active") {
    return STAGE_TONE.active;
  }
  const color = resolveBadgeColor(stage.color);
  if (color) return BADGE_OUTLINE[color];
  return STAGE_TONE[stage.stage_type] ?? STAGE_TONE.active;
}

/** "3.0 / 4" - a score next to the top of the vacancy scale it is on, in the
 * reader's locale. HRP-1331: no-break spaces keep it on one line. */
export function formatOnScale(
  score: number | null | undefined,
  scaleMax: number | null | undefined,
  locale: string,
): string {
  if (score === null || score === undefined) return "—";
  const value = formatScore(score, locale);
  return scaleMax ? `${value}\u00a0/\u00a0${scaleMax}` : value;
}

/** Where the manager-assessment rounds of a candidacy are scored: the
 * block on the candidate page, which scrolls itself to the live round. */
export function roundsHref(
  row: Pick<CandidateVacancyEnrichedRow, "candidate_id" | "vacancy_id">,
): string {
  return `/recruitment/candidates/${row.candidate_id}?vacancyId=${row.vacancy_id}#manager-assessments`;
}

/** What the short dialog accepts: a plain decimal, with a comma or a dot -
 * `type="number"` reads "3,5" as nothing in a browser of another locale. */
export function parseScore(value: string): number {
  const raw = value.trim().replace(",", ".");
  return /^\d+(\.\d+)?$/.test(raw) ? Number(raw) : NaN;
}

export function StageSelect({
  row,
  stages,
  disabled,
  disabledReason,
  onSelect,
  testId,
  className,
}: {
  row: CandidateVacancyEnrichedRow;
  stages: VacancyStage[];
  disabled: boolean;
  /** Why the select is locked, for whoever cannot move the candidate. */
  disabledReason?: string | null;
  onSelect: (row: CandidateVacancyEnrichedRow, stageId: string) => void;
  testId: string;
  className?: string;
}) {
  const t = useTranslations("recruitment");
  const stageName = (id: unknown) =>
    stages.find((s) => s.id === id)?.name ??
    row.stage?.name ??
    t("candidatesTableSetStage");
  const name = stageName(row.stage_id);
  return (
    <Select
      value={row.stage_id ?? undefined}
      onValueChange={(v) => onSelect(row, v as string)}
      disabled={disabled}
    >
      <SelectTrigger
        size="sm"
        className={cn("border", stageToneFor(row.stage), className)}
        // HRP-1331: the full stage name, with the lock reason when locked -
        // a read-only user cannot open the list to read it there.
        title={
          disabled && disabledReason
            ? t("stageSelectLockedTitle", { stage: name, reason: disabledReason })
            : name
        }
        data-testid={testId}
      >
        {/* HRP-1331: the name can break anywhere, so the trigger's minimum
            is its padding, not the whole name: a narrow trigger shows the
            first line with an ellipsis, and a trigger with room grows to the
            whole name. The full name is always in the title.
            HRP-1322 (QA 21.12): `break-all`, not a break at a word - the
            first line fills to the trigger's edge ("Interview with man…"),
            where a word break left it at "Interview with…" and blank after. */}
        <SelectValue placeholder={t("candidatesTableSetStage")} className="min-w-0">
          {/* HRP-181 REDO #2: render the stage name, not the raw uuid */}
          {(value) => (
            <span className="line-clamp-1 whitespace-normal break-all">
              {stageName(value)}
            </span>
          )}
        </SelectValue>
      </SelectTrigger>
      {/* The trigger can be narrower than a stage name; the list sizes to its longest name
          instead, and a name longer than the 320 px cap wraps. */}
      <SelectContent className="w-max min-w-(--anchor-width) max-w-80">
        {stages.map((s) => (
          <SelectItem key={s.id} value={s.id} className="[&>span:first-child]:whitespace-normal">
            {s.name}
          </SelectItem>
        ))}
      </SelectContent>
    </Select>
  );
}

/** "Save the manager's score" on a row, a board card or the rail.
 *
 * Rounds outrank the dialog: once the candidacy has a manager-assessment
 * round the score is the round's (the server refuses the PATCH), so the
 * action becomes the way to the rounds instead of a dialog whose number
 * the next recompute would silently replace.
 *
 * HRP-1331: a closed candidacy (hired with a score, rejected, withdrew)
 * offers no score action at all - the same "closed" the decisions filter
 * counts. "Hired, score missing" keeps it: that status asks for the score. */
export function ScoreAction({
  row,
  canScore,
  lockedReason,
  onScore,
  testId,
  button = false,
}: {
  row: CandidateVacancyEnrichedRow;
  canScore: boolean;
  lockedReason: string | null;
  onScore: (row: CandidateVacancyEnrichedRow) => void;
  testId: string;
  /** A real button (the rail) rather than a link-like line in a cell. */
  button?: boolean;
}) {
  const t = useTranslations("recruitment");
  // HRP-1331: the one end rule the rail's Hire / Reject follow; an ended
  // candidacy is scored only when it is "Hired, score missing".
  if (candidacyEnded(row) && row.decision_status !== "hired_score_missing") {
    return null;
  }
  const linkClass =
    "mt-1 block w-full text-[11px] underline underline-offset-2 hover:opacity-80";
  if (row.has_manager_round) {
    const label = t("managerScoreInRounds");
    return button ? (
      <Button
        size="sm"
        render={<Link href={roundsHref(row)} />}
        data-testid={testId}
        data-mode="rounds"
      >
        {label}
      </Button>
    ) : (
      <Link
        href={roundsHref(row)}
        className={linkClass}
        data-testid={testId}
        data-mode="rounds"
      >
        {label}
      </Link>
    );
  }
  const label =
    row.manager_score === null ? t("managerScoreSet") : t("managerScoreChange");
  const title = canScore ? undefined : (lockedReason ?? undefined);
  return button ? (
    <Button
      size="sm"
      onClick={() => onScore(row)}
      disabled={!canScore}
      title={title}
      data-testid={testId}
      data-mode="dialog"
    >
      {label}
    </Button>
  ) : (
    <button
      type="button"
      onClick={() => onScore(row)}
      disabled={!canScore}
      title={title}
      className={cn(
        linkClass,
        "disabled:cursor-not-allowed disabled:no-underline disabled:opacity-50",
      )}
      data-testid={testId}
      data-mode="dialog"
    >
      {label}
    </button>
  );
}

function ManagerScoreDialog({
  row,
  onClose,
  onSave,
}: {
  row: CandidateVacancyEnrichedRow;
  onClose: () => void;
  onSave: (score: number) => Promise<boolean>;
}) {
  const t = useTranslations("recruitment");
  const tc = useTranslations("common");
  const locale = useLocale();
  // The score is typed on the vacancy scale - the units the queue compares
  // it with the AI in, and the bounds the server checks it against.
  const min = row.scale_min ?? 0;
  const max = row.scale_max ?? 10;
  const [value, setValue] = useState(
    row.manager_score !== null ? String(row.manager_score) : "",
  );
  const [touched, setTouched] = useState(false);
  const [saving, setSaving] = useState(false);

  const score = parseScore(value);
  const valid = Number.isFinite(score) && score >= min && score <= max;
  const showError = touched && !valid;

  async function submit(event: FormEvent) {
    event.preventDefault();
    setTouched(true);
    if (!valid) return;
    setSaving(true);
    const saved = await onSave(score);
    setSaving(false);
    if (saved) onClose();
  }

  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent data-testid="manager-score-dialog">
        <form onSubmit={submit} className="grid gap-4" noValidate>
          <DialogHeader>
            <DialogTitle>
              {t("managerScoreDialogTitle", {
                name: row.candidate_name || t("candidatesTableCandidateFallback"),
              })}
            </DialogTitle>
            <DialogDescription>
              {t("managerScoreDialogDescription", { min, max })}
            </DialogDescription>
          </DialogHeader>
          <div className="space-y-1.5">
            <Label htmlFor="manager-score-input">
              {t("managerScoreDialogLabel")}
            </Label>
            <Input
              id="manager-score-input"
              type="text"
              inputMode="decimal"
              autoComplete="off"
              value={value}
              onChange={(e) => setValue(e.target.value)}
              aria-invalid={showError}
              aria-describedby={
                showError ? "manager-score-dialog-error" : undefined
              }
              autoFocus
              data-testid="manager-score-dialog-input"
            />
            {showError && (
              <p
                id="manager-score-dialog-error"
                role="alert"
                className="text-xs text-destructive"
                data-testid="manager-score-dialog-error"
              >
                {t("managerScoreDialogRange", { min, max })}
              </p>
            )}
            {row.ai_score_on_scale != null && (
              <p className="text-xs text-muted-foreground">
                {t("managerScoreDialogAi", {
                  score: formatOnScale(row.ai_score_on_scale, row.scale_max, locale),
                })}
              </p>
            )}
            {/* The status also reads the competences: an overall score
                equal to the AI's does not clear "Scores diverge" while
                one of them still splits the two. */}
            {(row.divergence_count ?? 0) > 0 && (
              <p
                className="text-xs text-muted-foreground"
                data-testid="manager-score-dialog-competences-note"
              >
                {t("managerScoreDialogCompetences", {
                  count: row.divergence_count ?? 0,
                })}
              </p>
            )}
            <p
              className="text-xs text-muted-foreground"
              data-testid="manager-score-dialog-rounds-note"
            >
              {t("managerScoreDialogRounds")}
            </p>
          </div>
          <DialogFooter>
            <Button
              type="button"
              variant="outline"
              onClick={onClose}
              disabled={saving}
            >
              {tc("cancel")}
            </Button>
            <Button
              type="submit"
              disabled={saving}
              data-testid="manager-score-dialog-save"
            >
              {saving ? t("actionSaving") : t("save")}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}

interface CandidacyActions {
  /** Move to the stage with this id; a hired or rejected stage asks first. */
  selectStage: (row: CandidateVacancyEnrichedRow, stageId: string) => void;
  /** Hire / Reject: the first stage of that type in the funnel, confirmed. */
  decide: (
    row: CandidateVacancyEnrichedRow,
    type: "terminal_positive" | "terminal_negative",
  ) => void;
  openScore: (row: CandidateVacancyEnrichedRow) => void;
  /** A save of this row is on its way: its controls wait for the answer,
   * or a second quick choice would race the first into a false 412. */
  isBusy: (rowId: string) => boolean;
  /** The confirm and the score dialog; render once per surface. */
  dialogs: ReactNode;
}

export function useCandidacyActions({
  rows,
  stages,
  onUpdated,
  onStale,
}: {
  /** The rows as the surface holds them now. A dialog remembers only whose
   * it is and takes the row from here when it saves, so a save after a
   * re-read carries the version the server has. */
  rows: CandidateVacancyEnrichedRow[];
  stages: VacancyStage[];
  /** The row as the server now has it - swap it in. */
  onUpdated: (row: CandidateVacancyEnrichedRow) => void;
  /** Someone else changed the row first (412): re-read. */
  onStale: () => void;
}): CandidacyActions {
  const t = useTranslations("recruitment");
  const [pending, setPending] = useState<{
    rowId: string;
    stage: VacancyStage;
  } | null>(null);
  const [scoringId, setScoringId] = useState<string | null>(null);
  const [busy, setBusy] = useState<ReadonlySet<string>>(new Set());

  const patch = useCallback(
    async (
      rowId: string,
      body: { stage_id: string } | { manager_score: number },
      done: string,
      failed: string,
    ): Promise<boolean> => {
      const row = rows.find((r) => r.id === rowId);
      if (!row) return false;
      setBusy((prev) => new Set(prev).add(rowId));
      try {
        // HRP-181 REDO Sweep S2: the version-based If-Match makes the
        // backend's optimistic lock answer 412 when another editor changed
        // this row first, so two people cannot race one candidacy.
        const updated = await api.patch<CandidateVacancyEnrichedRow>(
          `/recruitment/candidate-vacancies/${rowId}`,
          body,
          { headers: { "If-Match": `W/"${row.version}"` } },
        );
        onUpdated(updated);
        toast.success(done);
        return true;
      } catch (err) {
        const stale = err instanceof ApiError && err.status === 412;
        // A round began while the dialog was open: the score is the
        // round's now, and the re-read row says so.
        const toRounds =
          err instanceof ApiError &&
          err.code === "manager_score_set_by_rounds";
        toast.error(
          stale
            ? t("candidatesTableRowChanged")
            : err instanceof Error
              ? err.message
              : failed,
        );
        if (toRounds) setScoringId(null);
        if (stale || toRounds) onStale();
        return false;
      } finally {
        setBusy((prev) => {
          const next = new Set(prev);
          next.delete(rowId);
          return next;
        });
      }
    },
    [onStale, onUpdated, rows, t],
  );

  const move = useCallback(
    (rowId: string, stage: VacancyStage) =>
      patch(
        rowId,
        { stage_id: stage.id },
        t("candidatesTableToastMovedTo", { stage: stage.name }),
        t("candidatesTableStageChangeFailed"),
      ),
    [patch, t],
  );

  const moveTo = useCallback(
    (row: CandidateVacancyEnrichedRow, stage: VacancyStage | undefined) => {
      if (!stage || stage.id === row.stage_id) return;
      if (
        stage.stage_type === "terminal_positive" ||
        stage.stage_type === "terminal_negative"
      ) {
        setPending({ rowId: row.id, stage });
        return;
      }
      void move(row.id, stage);
    },
    [move],
  );

  const selectStage = useCallback(
    (row: CandidateVacancyEnrichedRow, stageId: string) =>
      moveTo(
        row,
        stages.find((s) => s.id === stageId),
      ),
    [moveTo, stages],
  );

  const decide = useCallback(
    (
      row: CandidateVacancyEnrichedRow,
      type: "terminal_positive" | "terminal_negative",
    ) =>
      moveTo(
        row,
        stages.find((s) => s.stage_type === type),
      ),
    [moveTo, stages],
  );

  const openScore = useCallback(
    (row: CandidateVacancyEnrichedRow) => setScoringId(row.id),
    [],
  );
  const isBusy = useCallback((rowId: string) => busy.has(rowId), [busy]);

  const pendingRow = pending
    ? rows.find((r) => r.id === pending.rowId)
    : undefined;
  const scoringRow = scoringId
    ? rows.find((r) => r.id === scoringId)
    : undefined;

  const dialogs = (
    <>
      <ConfirmDialog
        open={!!pending}
        onOpenChange={(o) => {
          if (!o) setPending(null);
        }}
        title={
          pending
            ? t("candidatesTableMoveTitle", {
                name:
                  pendingRow?.candidate_name ||
                  t("candidatesTableCandidateFallback"),
                stage: pending.stage.name,
              })
            : ""
        }
        description={t("candidatesTableTerminalDescription")}
        confirmLabel={t("candidatesTableConfirmMove")}
        destructive={pending?.stage.stage_type === "terminal_negative"}
        onConfirm={async () => {
          if (pending) await move(pending.rowId, pending.stage);
        }}
        testId="vacancy-stage-terminal-confirm-modal"
      />
      {scoringRow && (
        <ManagerScoreDialog
          // One dialog per person: the typed number is not the next row's.
          key={scoringRow.id}
          row={scoringRow}
          onClose={() => setScoringId(null)}
          onSave={(score) =>
            patch(
              scoringRow.id,
              { manager_score: score },
              t("managerScoreSaved"),
              t("candidateSaveFailed"),
            )
          }
        />
      )}
    </>
  );

  return { selectStage, decide, openScore, isBusy, dialogs };
}
