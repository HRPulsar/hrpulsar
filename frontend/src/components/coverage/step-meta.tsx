"use client";

// HRP-1280: the one line under a step's title on the map and in the table -
// who is on it, or what is missing - in the screen's four words. The panel
// says the same at length.

import { useCallback } from "react";
import { useTranslations } from "next-intl";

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
