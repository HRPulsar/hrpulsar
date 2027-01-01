"use client";

import { useMemo } from "react";
import { useTranslations } from "next-intl";
import { toast } from "sonner";

import { AccessDialog, type AccessSource } from "@/components/coverage/access-dialog";
import { errorText } from "@/lib/api";
import { type BotSkill, type SkillRuleRoleCode, botSkillsApi } from "@/lib/api/bot-skills";

const ROLE_CODES: SkillRuleRoleCode[] = [
  "manager",
  "recruiter",
  "hiring_manager",
  "hr",
  "employee",
];

/** HRP-1360: who reads and edits a skill - Coverage's dialog over the
 * skill's calls and with its words. */
export function SkillAccessDialog({
  skill,
  onClose,
  onOwnerChanged,
  onRefused,
}: {
  skill: BotSkill;
  onClose: () => void;
  onOwnerChanged: () => void;
  /** Must be stable between renders. True when the refusal takes the dialog
   * away: what it could not even read is then said here. */
  onRefused: (err: unknown) => boolean;
}) {
  const t = useTranslations("botSkills");
  const tc = useTranslations("common");
  const source = useMemo<AccessSource>(() => {
    // A failed read shows a line inside the dialog, a failed write a toast.
    const read = <T,>(call: Promise<T>) => {
      call.catch((err) => {
        if (onRefused(err)) toast.error(errorText(err, tc("loadFailed")));
      });
      return call;
    };
    const write = <T,>(call: Promise<T>) => {
      call.catch(onRefused);
      return call;
    };
    return {
      getAccess: (id) => read(botSkillsApi.getAccess(id)),
      setAccess: (id, body) => write(botSkillsApi.setAccess(id, body)),
      listPeople: (id) => read(botSkillsApi.listPeople(id)),
      changeOwner: (id, userId) => write(botSkillsApi.setOwner(id, userId)),
      roleCodes: ROLE_CODES,
    };
  }, [onRefused, tc]);
  return (
    <AccessDialog
      testIdPrefix="bot-skill-access"
      containerId={skill.id}
      canChangeOwner={skill.my_access === "admin"}
      onClose={onClose}
      onOwnerChanged={onOwnerChanged}
      source={source}
      texts={{
        title: t("accessTitle"),
        description: t("accessText"),
        rules: t("accessRules"),
        companyNote: t("accessCompanyNote"),
        everyoneNote: t("accessEveryoneNote"),
        // No step: an owner may just not see its process, so it is said to
        // them all the same; for an admin the step is deleted.
        note:
          skill.source === "coverage" && !(skill.my_access === "admin" && skill.step_id === null)
            ? t("accessCoverageNote")
            : undefined,
      }}
    />
  );
}
