"use client";

import Link from "next/link";
import { useTranslations } from "next-intl";

import { usePermissions } from "@/hooks/use-permissions";
import type { BotSkill, SkillSource } from "@/lib/api/bot-skills";

/** Catalog keys of the sources, written out for the orphan-key guard. */
export const SOURCE_LABEL: Record<SkillSource, string> = {
  coverage: "sourceCoverage",
  upload: "sourceUpload",
};

/** "Process · step 2"; a dash when there is no process or the reader may not
 * open it, plain text when they have no Coverage to go to. */
export function SkillProcess({ skill }: { skill: BotSkill }) {
  const t = useTranslations("botSkills");
  const { canViewCoverage } = usePermissions();
  if (skill.process_id === null) return "—";
  return (
    <>
      {canViewCoverage ? (
        <Link href={`/coverage/${skill.process_id}`} className="hover:underline">
          {skill.process_title}
        </Link>
      ) : (
        skill.process_title
      )}
      {skill.step_position !== null && ` · ${t("step", { position: skill.step_position })}`}
    </>
  );
}
