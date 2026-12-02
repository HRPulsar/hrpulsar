"use client";

// HRP-871: what a human match stands on - the person's competences behind
// the step's capabilities, each with the score of the latest completed
// assessment against the passing score of their grade specialization. A
// match is always confirmed by an assessment (HRP-913); a competence the
// grade matrix only expects is listed after, without a score. Several equal
// candidates (HRP-913) open one drawer, a block per person.
//
// The shell and the row idiom follow the Talent Market match drawer
// (competence on the left, the percent on the right). Its requirement blocks
// are editors over a talent card and do not fit this data. Purely
// presentational: the grounds arrive on the coverage row, and a reader who
// may not see the person has no candidate to open this from.

import { useTranslations } from "next-intl";

import { Badge } from "@/components/ui/badge";
import { Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle } from "@/components/ui/sheet";
import { BADGE_COLOR } from "@/lib/badge-tones";
import type { CoverageHuman } from "@/lib/api/work";

export function MatchGroundsDrawer({
  people,
  count = people.length,
  capabilityLabel,
  onClose,
}: {
  people: CoverageHuman[];
  /** HRP-913 (review): how many the match found - `people` are the first
   * of them, as the row carries them. */
  count?: number;
  capabilityLabel: (code: string) => string;
  onClose: () => void;
}) {
  const t = useTranslations("coverage");
  const many = people.length > 1;
  const beyond = count - people.length;
  return (
    <Sheet open onOpenChange={(open) => !open && onClose()}>
      <SheetContent data-testid="coverage-grounds-drawer" data-label={people[0]?.label} data-count={people.length}>
        <SheetHeader>
          <SheetTitle data-testid="coverage-grounds-drawer-title">
            {beyond > 0
              ? t("groundsTitleFirst", { shown: people.length, count })
              : many
                ? t("groundsTitleMany", { count: people.length })
                : t("groundsTitle", { name: people[0]?.name ?? "" })}
          </SheetTitle>
          <SheetDescription data-testid="coverage-grounds-drawer-text">{t("groundsAssessedText")}</SheetDescription>
        </SheetHeader>
        <div className="flex-1 space-y-5 overflow-y-auto p-5">
          {people.map((human) => (
            <section
              key={human.employee_id}
              className="space-y-3"
              data-testid={`coverage-grounds-person-${human.employee_id}`}
            >
              {many && <p className="font-medium">{human.name}</p>}
              {human.passing_score != null && (
                <p
                  className="text-xs text-muted-foreground"
                  // HRP-913 (review): one per person when there are several.
                  data-testid={
                    many
                      ? `coverage-grounds-drawer-threshold-${human.employee_id}`
                      : "coverage-grounds-drawer-threshold"
                  }
                >
                  {t("groundsPassingScore", { percent: human.passing_score })}
                </p>
              )}
              <ul className="space-y-2">
                {(human.grounds ?? []).map((ground) => {
                  // A label, not a literal in the markup (as the Talent Market drawer does).
                  const percent =
                    ground.state === "assessed" && ground.percent !== null ? `${ground.percent}%` : null;
                  return (
                    <li
                      key={ground.competence_id}
                      className="flex items-center justify-between gap-3 rounded-md border p-3 text-sm"
                      data-testid={
                        many
                          ? `coverage-grounds-row-${human.employee_id}-${ground.competence_id}`
                          : `coverage-grounds-row-${ground.competence_id}`
                      }
                      data-state={ground.state}
                    >
                      <div className="min-w-0 flex-1">
                        <p className="truncate font-medium">{ground.title}</p>
                        <p className="text-xs text-muted-foreground">
                          {t("groundsCovers", { capabilities: ground.codes.map(capabilityLabel).join(", ") })}
                        </p>
                      </div>
                      {/* Grey, short, so the title keeps the room (HRP-871 REDO).
                          HRP-1278: says why it is there under a title that calls
                          every capability assessed - the grade expects it, the
                          match did not count it. */}
                      <Badge
                        variant="secondary"
                        className={`shrink-0 ${percent ? BADGE_COLOR.green : BADGE_COLOR.neutral}`}
                      >
                        {percent ?? t("groundsExpected")}
                      </Badge>
                    </li>
                  );
                })}
              </ul>
            </section>
          ))}
          {beyond > 0 && (
            <p className="text-xs text-muted-foreground" data-testid="coverage-grounds-drawer-beyond">
              {t("candidatesBeyond", { count: beyond })}
            </p>
          )}
        </div>
      </SheetContent>
    </Sheet>
  );
}
