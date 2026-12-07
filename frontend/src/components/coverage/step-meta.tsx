"use client";

// HRP-1280: the one line under a step's title on the map and in the table -
// who is on it, or what is missing - in the screen's four words. The panel
// says the same at length.

import { useCallback } from "react";
import { useTranslations } from "next-intl";

import { ActionDot } from "@/components/coverage/lane-look";
import { type Lane, whoOf } from "@/components/coverage/process-lanes";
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

/** HRP-1293: the parts of a card's second line, drawn joined by " · " on
 * one truncated line - who checks a step AI drafts, who answers for one AI
 * does. Nobody named yet stays on the first line ("not set"). HRP-1295: then
 * the runs its bots reported in 30 days, or that the bot went silent. */
export function useStepSecondLine(): (row: CoverageStep, lane: Lane) => string[] {
  const t = useTranslations("coverage");
  return useCallback(
    (row, lane) => {
      if (lane === "people") return [];
      const name = row.accountable?.name;
      const parts = name ? [t(lane === "review" ? "metaChecks" : "metaAnswers", { name })] : [];
      if (row.runs?.silent) parts.push(t("runsSilent"));
      else if (row.runs?.count_30d) parts.push(t("runsCount", { count: row.runs.count_30d }));
      return parts;
    },
    [t],
  );
}

/** The second line as the map's card and the table's row draw it: one
 * truncated line, the full text in `title`; a silent bot's part is orange,
 * after a dot. */
export function SecondLine({ row, parts, className }: { row: CoverageStep; parts: string[]; className: string }) {
  if (parts.length === 0) return null;
  const text = parts.join(" · ");
  const silent = row.runs?.silent ?? false;
  return (
    <span
      className={`truncate ${className}`}
      title={text}
      data-testid={`coverage-step-second-${row.step_id}`}
      data-silent={silent ? "" : undefined}
    >
      {silent ? (
        <>
          {parts.slice(0, -1).map((part) => `${part} · `)}
          <span className={META_TONE.action}>
            <span className="mr-1 inline-flex align-middle">
              <ActionDot />
            </span>
            {parts[parts.length - 1]}
          </span>
        </>
      ) : (
        text
      )}
    </span>
  );
}

export function useStepMeta(): (row: CoverageStep, lane: Lane, todos: TodoKey[]) => { text: string; tone: MetaTone } {
  const t = useTranslations("coverage");
  const packLabel = usePackLabel();
  return useCallback(
    (row, lane, todos) => {
      const who = whoOf(row);
      if (who.kind === "unclassified") return { text: t("metaUnclassified"), tone: "muted" };
      if (who.kind === "awaiting_role") return { text: t("metaChooseRole"), tone: "action" };
      if (todos.includes("people"))
        return who.kind === "suggested"
          ? { text: t("metaSuggested", { name: who.person.name }), tone: "action" }
          : { text: t("nobodyYet"), tone: "nobody" };
      if (todos.includes("checkers"))
        return { text: t(lane === "review" ? "metaCheckerNotSet" : "metaOwnerNotSet"), tone: "action" };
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
