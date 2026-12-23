"use client";

// HRP-1280: the line under a step's title on the map and in the table - who
// is on it, or that nobody is - in the screen's four words. HRP-1293: a
// second line names who checks or answers for it, or says nobody does yet.
// The panel says the same at length.

import { Fragment, useCallback } from "react";
import { useTranslations } from "next-intl";

import { ActionDot } from "@/components/coverage/lane-look";
import { type Lane, codeDoes, codeName, laneOf, stepLaneLabel, whoOf } from "@/components/coverage/process-lanes";
import type { CoverageStep, TodoKey } from "@/lib/api/work";

export type MetaTone = "muted" | "bot" | "action" | "nobody";

export const META_TONE: Record<MetaTone, string> = {
  muted: "text-muted-foreground",
  bot: "text-indigo-800 dark:text-indigo-300",
  action: "text-orange-700 dark:text-orange-400",
  nobody: "text-rose-700 dark:text-rose-400",
};

/** An AI role's name in the interface language; an unknown code reads as
 * itself, never as a raw message path. */
export function usePackLabel(): (code: string | null) => string {
  const tRef = useTranslations("reference");
  return useCallback(
    (code: string | null) => {
      if (!code) return "";
      const key = `agentPack.${code}.label`;
      return tRef.has(key) ? tRef(key) : code;
    },
    [tRef],
  );
}

/** A part of the second line: `missing` - nobody named where the step asks
 * for someone; `silent` - its bot stopped reporting. Both are orange. */
export interface SecondPart {
  text: string;
  tone?: "missing" | "silent";
}

/** HRP-1293: the parts of a card's second line, drawn joined by " · " on
 * one truncated line - who checks a step AI drafts, who answers for any
 * other, people's too; where the step asks for that person and nobody is
 * named, it says so here, and the first line keeps saying who drafts or does
 * the step. HRP-1295: then the runs its bots reported in 30 days, or that
 * the bot went silent - not on a step people do. */
export function useStepSecondLine(): (row: CoverageStep, lane: Lane) => SecondPart[] {
  const t = useTranslations("coverage");
  return useCallback(
    (row, lane) => {
      const parts: SecondPart[] = [];
      const review = lane === "review";
      const name = row.accountable?.name;
      if (name) parts.push({ text: t(review ? "metaChecks" : "metaAnswers", { name }) });
      else if (row.needs_accountable)
        parts.push({ text: t(review ? "metaCheckerNotSet" : "metaOwnerNotSet"), tone: "missing" });
      if (lane === "people") return parts;
      if (row.runs?.silent) parts.push({ text: t("runsSilent"), tone: "silent" });
      else if (row.runs?.count_30d) parts.push({ text: t("runsCount", { count: row.runs.count_30d }) });
      return parts;
    },
    [t],
  );
}

/** The second line as the map's card and the table's row draw it: one
 * truncated line, the full text in `title`; a part that asks for something
 * - a checker nobody named, a silent bot - is orange, after the open item's
 * dot. */
export function SecondLine({ row, parts, className }: { row: CoverageStep; parts: SecondPart[]; className: string }) {
  if (parts.length === 0) return null;
  return (
    <span
      className={`truncate ${className}`}
      title={parts.map((part) => part.text).join(" · ")}
      data-testid={`coverage-step-second-${row.step_id}`}
      data-silent={row.runs?.silent ? "" : undefined}
      data-missing={parts.some((part) => part.tone === "missing") ? "" : undefined}
    >
      {parts.map((part, i) => (
        <Fragment key={part.text}>
          {i > 0 && " · "}
          {part.tone ? (
            <span className={META_TONE.action}>
              <span className="mr-1 inline-flex align-middle">
                <ActionDot />
              </span>
              {part.text}
            </span>
          ) : (
            part.text
          )}
        </Fragment>
      ))}
    </span>
  );
}

export function useStepMeta(): (row: CoverageStep, todos: TodoKey[]) => { text: string; tone: MetaTone } {
  const t = useTranslations("coverage");
  const packLabel = usePackLabel();
  return useCallback(
    (row, todos) => {
      const who = whoOf(row);
      if (who.kind === "unclassified") return { text: t("metaUnclassified"), tone: "muted" };
      if (who.kind === "awaiting_role") return { text: t("metaChooseRole"), tone: "action" };
      if (todos.includes("people"))
        return who.kind === "suggested"
          ? { text: t("metaSuggested", { name: who.person.name }), tone: "action" }
          : { text: t("nobodyYet"), tone: "nobody" };
      // HRP-1293 (QA 14.12): a checker or an owner nobody named is the
      // second line's to say - this one always says who drafts or does it.
      // HRP-1324: code is "Your code" by the name the panel shows, not an
      // AI's line; without a name the step's chip says what it is.
      if (codeDoes(row)) {
        const name = codeName(row);
        return { text: name ? t("metaYourCode", { name }) : t(stepLaneLabel(row, laneOf(row))), tone: "bot" };
      }
      if (who.kind === "bot") return { text: t("metaYourBot", { name: who.name }), tone: "bot" };
      if (who.kind === "role")
        return who.packCode
          ? { text: t("metaRoleNoBot", { role: packLabel(who.packCode) }), tone: "muted" }
          : { text: t("metaNoRole"), tone: "muted" };
      if (who.kind === "assigned")
        return {
          text: t("metaAssigned", { name: who.people[0].name, count: who.people.length - 1 }),
          tone: "muted",
        };
      if (who.kind === "suggested") return { text: t("metaSuggested", { name: who.person.name }), tone: "action" };
      return { text: t("nobodyYet"), tone: "nobody" };
    },
    [t, packLabel],
  );
}
