import { api } from "@/lib/api";
import type { ContainerOwner, ProcessPerson, Visibility } from "@/lib/api/work";

/** HRP-1361: the client of `/api/bot-skills`, the team's library of
 * `SKILL.md` files. The shapes mirror backend/app/modules/bot_skills/schemas.py
 * and are held to it by test_bot_skills_front_back_parity.py. */

export type SkillSource = "coverage" | "upload";
export type SkillVersionSource = "coverage" | "upload" | "edit" | "restore";
/** What the caller may do with one skill, the strongest first. */
export type SkillAccessLevel = "admin" | "owner" | "edit" | "read";
/** Coverage's roles and `hr`. */
export type SkillRuleRoleCode = "manager" | "recruiter" | "hiring_manager" | "employee" | "hr";

export interface BotSkill {
  id: string;
  name: string;
  title: string;
  source: SkillSource;
  /** The process and the step are null when there is none, when it was
   * deleted, and when the reader may not open the process. */
  process_id: string | null;
  process_title: string | null;
  step_id: string | null;
  step_title: string | null;
  step_position: number | null;
  current_version: number;
  current_version_at: string;
  owner: { user_id: string; name: string } | null;
  visibility: Visibility;
  my_access: SkillAccessLevel;
}

export interface BotSkillList {
  items: BotSkill[];
  total: number;
}

export interface BotSkillUpload extends BotSkill {
  created: boolean;
  /** The number this file got. */
  version: number;
  /** How many other files of the archive were not stored. */
  ignored_files: number;
}

export interface BotSkillVersion {
  version: number;
  created_at: string;
  author_name: string | null;
  source: SkillVersionSource;
}

export interface BotSkillVersionText extends BotSkillVersion {
  /** As stored: what an editor starts from. */
  body: string;
  /** As it leaves the platform: the preview, Copy and the file. */
  handed_out: string;
}

/** Exactly one target is set; `label` is a position's title or an
 * employee's name. */
export interface SkillAccessRule {
  role_code: SkillRuleRoleCode | null;
  position_id: string | null;
  employee_id: string | null;
  label?: string | null;
}

export interface BotSkillAccess {
  visibility: Visibility;
  owner: ContainerOwner | null;
  rules: SkillAccessRule[];
}

export const BOT_SKILLS_PAGE_SIZE = 50;

export const botSkillsApi = {
  list: (filters: { q?: string; source?: SkillSource; processId?: string; skip?: number }) => {
    const params = new URLSearchParams({
      skip: String(filters.skip ?? 0),
      limit: String(BOT_SKILLS_PAGE_SIZE),
    });
    if (filters.q) params.set("q", filters.q);
    if (filters.source) params.set("source", filters.source);
    if (filters.processId) params.set("process_id", filters.processId);
    return api.get<BotSkillList>(`/bot-skills?${params}`);
  },
  get: (id: string) => api.get<BotSkill>(`/bot-skills/${id}`),
  remove: (id: string) => api.delete<void>(`/bot-skills/${id}`),
  /** Without `skillId` the `name` in the file decides: a new skill, or the
   * next version of the one that has it. */
  upload: (file: File, skillId?: string) => {
    const form = new FormData();
    form.append("file", file);
    if (skillId) form.append("skill_id", skillId);
    return api.postForm<BotSkillUpload>("/bot-skills/upload", form);
  },
  download: (id: string) => api.fetchBlob(`/bot-skills/${id}/skill.md`),

  listVersions: (id: string) => api.get<BotSkillVersion[]>(`/bot-skills/${id}/versions`),
  getVersion: (id: string, version: number) =>
    api.get<BotSkillVersionText>(`/bot-skills/${id}/versions/${version}`),
  downloadVersion: (id: string, version: number) =>
    api.fetchBlob(`/bot-skills/${id}/versions/${version}/skill.md`),
  writeVersion: (id: string, body: string) =>
    api.post<BotSkill>(`/bot-skills/${id}/versions`, { body }),
  restoreVersion: (id: string, version: number) =>
    api.post<BotSkill>(`/bot-skills/${id}/versions/${version}/restore`),

  getAccess: (id: string) => api.get<BotSkillAccess>(`/bot-skills/${id}/access`),
  // `rules` replaces the stored list, so it always goes with the visibility.
  setAccess: (id: string, body: { visibility: Visibility; rules: SkillAccessRule[] }) =>
    api.put<BotSkillAccess>(`/bot-skills/${id}/access`, body),
  listPeople: (id: string) => api.get<ProcessPerson[]>(`/bot-skills/${id}/people`),
  setOwner: (id: string, ownerId: string) =>
    api.post<BotSkill>(`/bot-skills/${id}/owner`, { owner_id: ownerId }),
};

/** Hands a downloaded skill to the browser under the one name bots read. */
export function saveSkillFile(blob: Blob): void {
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = "SKILL.md";
  a.click();
  URL.revokeObjectURL(url);
}
