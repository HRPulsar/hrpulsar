"use client";

// HRP-866 (W6-10): the bots a process needs, by AI role - the number of
// distinct roles is the number of bots to set up. HRP-1280: folded by
// default under the map; To finish and the step panel carry the actions,
// this is the overview by role. Nothing is fetched: the groups are folded
// on the client from the coverage the page already holds.

import { useLocale, useTranslations } from "next-intl";
import { Bot, ChevronRight, FileText } from "lucide-react";

import { Button } from "@/components/ui/button";
import { RegisterAgentInline } from "@/components/coverage/register-agent-inline";
import { hoursAfter } from "@/components/coverage/process-lanes";
import { instructionLabel } from "@/components/coverage/step-panel";
import { CANDIDATE_MODES, type CoverageStep } from "@/lib/api/work";

interface AgentGroup {
  packCode: string;
  packId: string | null;
  /** The role's registered agents on the group's steps, by name - not the
   * ones put on a step by hand (HRP-1291), named under their step. */
  agentNames: string[];
  steps: CoverageStep[];
  /** Yearly hours the group frees - an estimated step's hours, less
   * what its checker keeps when the step goes to review. */
  hours: number;
  ready: number;
}

/** HRP-861: the yearly hours a step takes off people - its hours less what
 * stays with them (`hoursAfter`); `coverage.freed_hours` on the backend is
 * the same formula. */
function freedHours(step: CoverageStep): number {
  return (step.hours_per_year ?? 0) - (hoursAfter(step) ?? 0);
}

/** The steps AI takes, grouped by AI role. A step is in when its verdict is
 * `agent` - an AI role covers it and the company named no person to do it -
 * and its mode is one AI produces work in. Largest yearly hours first; the
 * first step's position settles a tie.
 * `backend/app/modules/work/bundle.py::agent_groups` is the same rule, so
 * the downloaded README lists what this section shows. */
export function agentGroups(steps: CoverageStep[]): AgentGroup[] {
  const groups = new Map<string, AgentGroup>();
  for (const step of [...steps].sort((a, b) => a.position - b.position)) {
    const code = step.agent?.pack_code;
    if (step.verdict !== "agent" || !code || !step.mode || !CANDIDATE_MODES.includes(step.mode)) {
      continue;
    }
    // One group per pack, not per code: the tenant's own pack may share a
    // built-in one's code (HRP-911).
    const key = step.agent?.pack_id ?? code;
    let group = groups.get(key);
    if (!group) {
      group = { packCode: code, packId: null, agentNames: [], steps: [], hours: 0, ready: 0 };
      groups.set(key, group);
    }
    group.steps.push(step);
    group.hours += freedHours(step);
    group.packId ??= step.agent?.pack_id ?? null;
    if (step.skill_status === "ready") group.ready += 1;
    const name = step.agent?.agent_name;
    if (name && !step.agent?.agent_manual && !group.agentNames.includes(name)) group.agentNames.push(name);
  }
  return [...groups.values()].sort(
    (a, b) => b.hours - a.hours || a.steps[0].position - b.steps[0].position,
  );
}

interface AgentGuideProps {
  steps: CoverageStep[];
  canEdit: boolean;
  canRegisterAgent: boolean;
  packLabel: (code: string | null) => string;
  /** Opens the step's instruction dialog - the page owns it. */
  onSkill: (step: CoverageStep) => void;
  onChanged: () => void;
}

export function AgentGuide({ steps, canEdit, canRegisterAgent, packLabel, onSkill, onChanged }: AgentGuideProps) {
  const t = useTranslations("coverage");
  const locale = useLocale();
  const groups = agentGroups(steps);
  // No step for a bot, no section: an empty frame answers nothing.
  if (groups.length === 0) return null;

  return (
    // The ids read `coverage-guide-*`, not `coverage-agent-guide-*`: the
    // latter falls under the panel's `[data-testid^="coverage-agent-"]`.
    <details className="group rounded-xl border bg-muted/40" data-testid="coverage-guide">
      <summary className="flex cursor-pointer list-none items-center gap-2 px-4 py-3 [&::-webkit-details-marker]:hidden">
        <ChevronRight className="size-4 transition-transform group-open:rotate-90" aria-hidden="true" />
        <Bot className="size-4 text-indigo-700 dark:text-indigo-300" aria-hidden="true" />
        <span className="font-semibold" data-testid="coverage-guide-title">
          {t("rolesGuideTitle", { count: groups.length })}
        </span>
      </summary>
      <div className="space-y-4 px-4 pb-4">
        <p className="max-w-3xl text-sm text-muted-foreground">{t("rolesGuideText")}</p>
        <ul className="space-y-4">
          {groups.map((group) => {
            // ponytail: the testid goes by code, so the tenant's own pack with a
            // built-in code reads as the built-in one; add a title when tenants get own packs.
            const testId = `coverage-guide-group-${group.packCode}`;
            // HRP-1291: "not named yet" only while a step of the role has no
            // bot at all; with a bot of its own on every step, no role line.
            const noBot = group.agentNames.length === 0 && group.steps.some((s) => !s.agent?.agent_id);
            return (
              <li
                key={group.packId ?? group.packCode}
                className="space-y-2 border-t pt-4 first:border-t-0 first:pt-0"
                data-testid={testId}
                data-hours={group.hours}
              >
                <div className="flex flex-wrap items-baseline justify-between gap-x-4 gap-y-1">
                  <p className="font-medium">{packLabel(group.packCode)}</p>
                  <span className="text-sm tabular-nums text-muted-foreground" data-testid={`${testId}-hours`}>
                    {group.hours > 0
                      ? t("rolesGuideHours", { hours: Math.round(group.hours).toLocaleString(locale) })
                      : t("rolesGuideHoursUnknown")}
                  </span>
                </div>
                <p className="flex flex-wrap gap-x-3 gap-y-1 text-sm text-muted-foreground">
                  {(group.agentNames.length > 0 || noBot) && (
                    <span data-testid={`${testId}-agent`} data-registered={!noBot}>
                      {noBot ? t("rolesGuideNoBot") : t("rolesGuideBot", { name: group.agentNames.join(", ") })}
                    </span>
                  )}
                  <span data-testid={`${testId}-skills`}>
                    {t("rolesGuideInstructions", { ready: group.ready, total: group.steps.length })}
                  </span>
                </p>
                {canRegisterAgent && group.packId && noBot && (
                  <RegisterAgentInline
                    packId={group.packId}
                    // One bot for the whole role: it has to cover every step.
                    codes={group.steps.flatMap((s) => s.codes)}
                    packManual={group.steps.every((s) => s.agent?.pack_manual)}
                    testId={`${testId}-use-agent`}
                    onRegistered={onChanged}
                  />
                )}
                <ul className="space-y-1.5">
                  {group.steps.map((step) => (
                    <li key={step.step_id} className="flex flex-wrap items-center justify-between gap-x-3 gap-y-1 text-sm">
                      <span className="min-w-0 break-words">
                        {t("rolesGuideStep", { position: step.position, title: step.title })}
                        {step.agent?.agent_manual && step.agent.agent_name && !group.agentNames.includes(step.agent.agent_name) && (
                          <span className="block text-xs text-muted-foreground" data-testid={`coverage-guide-step-bot-${step.step_id}`}>
                            {t("botForStep", { name: step.agent.agent_name })}
                          </span>
                        )}
                      </span>
                      <Button
                        size="sm"
                        variant={step.skill_status === "ready" ? "outline" : "ghost"}
                        disabled={step.skill_status === "generating" || (!canEdit && step.skill_status !== "ready")}
                        title={!canEdit && step.skill_status !== "ready" ? t("instructionReadOnlyHint") : undefined}
                        onClick={() => onSkill(step)}
                        data-testid={`coverage-guide-skill-${step.step_id}`}
                        data-status={step.skill_status}
                      >
                        <FileText className="size-3.5" />
                        {instructionLabel(t, step.skill_status)}
                      </Button>
                    </li>
                  ))}
                </ul>
              </li>
            );
          })}
        </ul>
      </div>
    </details>
  );
}
