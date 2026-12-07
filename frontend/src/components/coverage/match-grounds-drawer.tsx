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
//
// HRP-1281: no passing score - the drawer lists what can confirm each
// capability. A competence assessed below the bar shows its score in amber,
// and someone allowed to plan development gets the person's plan from that
// assessment, as the growth zones of a finished assessment offer it.

import { useEffect, useState } from "react";
import Link from "next/link";
import { useTranslations } from "next-intl";

import { Badge } from "@/components/ui/badge";
import { buttonVariants } from "@/components/ui/button";
import { Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle } from "@/components/ui/sheet";
import { usePermissions } from "@/hooks/use-permissions";
import { api } from "@/lib/api";
import { BADGE_COLOR } from "@/lib/badge-tones";
import { createPdpHref } from "@/lib/employee-actions";
import { isTerminalPDPStatus } from "@/lib/pdp-status";
import type { PDP } from "@/lib/types";
import type { CoverageHuman } from "@/lib/api/work";

const BADGE_OF_STATE = {
  assessed: BADGE_COLOR.green,
  below: BADGE_COLOR.amber,
  expected: BADGE_COLOR.neutral,
} as const;

/** HRP-1281: the person's development plan from the assessment behind their
 *  first score below the bar - opened when a live one exists, else created
 *  with every competence that assessment put below it. */
function PlanLink({ human }: { human: CoverageHuman }) {
  const t = useTranslations("coverage");
  const { canManageSection } = usePermissions();
  const allowed = canManageSection("development");
  const below = (human.grounds ?? []).filter((g) => g.state === "below" && g.assessment_id);
  const assessmentId = below[0]?.assessment_id ?? null;
  const [livePlan, setLivePlan] = useState<string | null>(null);
  useEffect(() => {
    if (!allowed || !assessmentId) return;
    let current = true;
    api
      .get<PDP[]>(`/pdp?employee_id=${human.employee_id}`)
      .then((plans) => {
        if (!current) return;
        const live = plans.find((p) => p.assessment_id === assessmentId && !isTerminalPDPStatus(p.status));
        setLivePlan(live?.id ?? null);
      })
      // The link just stays "Create", as on the assessment page.
      .catch(() => {});
    return () => {
      current = false;
    };
  }, [allowed, assessmentId, human.employee_id]);
  if (!allowed || !assessmentId) return null;
  const look = buttonVariants({ size: "sm", variant: "outline" });
  if (livePlan) {
    return (
      <Link href={`/development/${livePlan}`} className={look} data-testid={`coverage-grounds-open-plan-${human.employee_id}`}>
        {t("groundsOpenPlan")}
      </Link>
    );
  }
  const competenceIds = below.filter((g) => g.assessment_id === assessmentId).map((g) => g.competence_id);
  const href = `${createPdpHref(human.employee_id)}&assessment_id=${assessmentId}&competence_ids=${competenceIds.join(",")}`;
  return (
    <Link href={href} className={look} data-testid={`coverage-grounds-create-plan-${human.employee_id}`}>
      {t("groundsCreatePlan")}
    </Link>
  );
}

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
  const developable = people[0]?.label === "developable";
  return (
    <Sheet open onOpenChange={(open) => !open && onClose()}>
      <SheetContent data-testid="coverage-grounds-drawer" data-label={people[0]?.label} data-count={people.length}>
        <SheetHeader>
          <SheetTitle data-testid="coverage-grounds-drawer-title">
            {/* HRP-1281: developable people are not a match - say so. */}
            {developable
              ? beyond > 0
                ? t("groundsTitleDevelopableFirst", { shown: people.length, count })
                : many
                  ? t("groundsTitleDevelopableMany", { count: people.length })
                  : t("groundsTitleDevelopable", { name: people[0]?.name ?? "" })
              : beyond > 0
                ? t("groundsTitleFirst", { shown: people.length, count })
                : many
                  ? t("groundsTitleMany", { count: people.length })
                  : t("groundsTitle", { name: people[0]?.name ?? "" })}
          </SheetTitle>
          <SheetDescription data-testid="coverage-grounds-drawer-text">{t("groundsSubtitle")}</SheetDescription>
        </SheetHeader>
        <div className="flex-1 space-y-5 overflow-y-auto p-5">
          {people.map((human) => (
            <section
              key={human.employee_id}
              className="space-y-3"
              data-testid={`coverage-grounds-person-${human.employee_id}`}
            >
              {many && <p className="font-medium">{human.name}</p>}
              <ul className="space-y-2">
                {(human.grounds ?? []).map((ground) => {
                  // A label, not a literal in the markup (as the Talent Market drawer does).
                  const percent =
                    ground.state !== "expected" && ground.percent !== null ? `${ground.percent}%` : null;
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
                        className={`shrink-0 ${BADGE_OF_STATE[ground.state]}`}
                      >
                        {percent ?? t("groundsExpected")}
                      </Badge>
                    </li>
                  );
                })}
              </ul>
              <PlanLink human={human} />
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
