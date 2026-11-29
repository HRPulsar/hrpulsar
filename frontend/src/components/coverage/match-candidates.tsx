"use client";

// HRP-913: several people hold every capability of a step, confirmed by an
// assessment. The row names none of them by the alphabet: "Avery and 4
// more", and the click lists them - the executor picker's list, in its
// order - each with the score behind the step's capabilities and their
// load: the steps assigned to them in every process plus the ones of this
// process matched to them alone. An editor ticks one to assign them; a
// reader only compares. The row carries the first few in full; the rest
// are named in the picker, which lists everyone.

import { useState } from "react";
import { useTranslations } from "next-intl";
import { toast } from "sonner";

import { PeopleSelectList } from "@/components/people-select-list";
import { PersonLink, around } from "@/components/coverage/row-links";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { type CoverageHuman, type WorkStep, workApi } from "@/lib/api/work";

export function MatchCandidates({
  stepId,
  candidates,
  count,
  sentence,
  testId,
  onAssigned,
}: {
  stepId: string;
  /** The first of them, as the coverage row carries them. */
  candidates: CoverageHuman[];
  /** How many the match found - two or more. */
  count: number;
  /** Wraps "Avery and 4 more", as `backupPerson` wraps a single name. */
  sentence: (name: string) => string;
  testId: string;
  /** Editors only: called with the step once a tick assigned someone. */
  onAssigned?: (step: WorkStep) => void;
}) {
  const t = useTranslations("coverage");
  const tc = useTranslations("common");
  const [open, setOpen] = useState(false);
  const [saving, setSaving] = useState(false);
  const [first] = candidates;
  const beyond = count - candidates.length;

  async function assign(id: string) {
    if (!onAssigned) return;
    setSaving(true);
    try {
      const step = await workApi.updateStep(stepId, { executor_employee_ids: [id] });
      toast.success(t("assignSaved"));
      setOpen(false);
      onAssigned(step);
    } catch (err) {
      toast.error(err instanceof Error ? err.message : t("saveFailed"));
    } finally {
      setSaving(false);
    }
  }

  return (
    <span className="inline-flex flex-wrap items-baseline gap-x-1">
      {around(sentence, <PersonLink person={first} testId={`${testId}-first`} />)}
      <Popover open={open} onOpenChange={setOpen}>
        <PopoverTrigger
          className="rounded-sm underline decoration-dotted underline-offset-4 transition-colors hover:text-foreground focus:outline-none focus-visible:ring-2 focus-visible:ring-ring"
          aria-label={t("morePeopleAria", { count: count - 1 })}
          data-testid={`${testId}-more`}
          data-count={count}
        >
          {t("candidatesMore", { count: count - 1 })}
        </PopoverTrigger>
        <PopoverContent
          align="start"
          sideOffset={6}
          className="w-80 max-w-[90vw] space-y-2 rounded-md p-3 text-sm"
          data-testid={`${testId}-popover`}
        >
          <p className="text-xs text-muted-foreground">
            {t(onAssigned ? "candidatesHintAssign" : "candidatesHint", { count })}
          </p>
          <PeopleSelectList
            rows={candidates.map((p) => {
              const assigned = p.load_assigned ?? 0;
              const matched = p.load_matched ?? 0;
              return {
                id: p.employee_id,
                name: p.name,
                subtitle: p.position,
                aside: t("candidateAside", { score: p.score ?? 0, load: assigned + matched }),
                asideTitle: t("candidateLoadHint", { assigned, matched }),
                disabled: saving,
              };
            })}
            isSelected={() => false}
            onToggle={onAssigned ? (id) => void assign(id) : undefined}
            loadingLabel={tc("loading")}
            emptyLabel={t("assignNoMatch")}
            testId={`${testId}-list`}
            rowTestId={(id) => `${testId}-option-${id}`}
          />
          {beyond > 0 && (
            <p className="text-xs text-muted-foreground" data-testid={`${testId}-beyond`}>
              {t("candidatesBeyond", { count: beyond })}
            </p>
          )}
        </PopoverContent>
      </Popover>
    </span>
  );
}
