// HRP-756: the Coverage surface — work containers (a process or a
// project), their steps and the AI decomposition session that drafts them.
// Wire types mirror backend/app/modules/work/schemas.py.
import type { SubjectArea } from "@/lib/subject-areas";
import { api } from "../api";

export type ContainerType = "initiative" | "process";
export type ContainerStatus = "draft" | "active" | "archived";
export type Responsibility = "none" | "reputational" | "formal" | "regulatory";
export type Reversibility = "reversible" | "costly" | "irreversible";
export type OutputType = "draft" | "external_change";
export type StepState = "system_suggested" | "tenant_edited" | "accepted";
export type SessionStatus =
  | "pending"
  | "running"
  | "ready"
  | "error"
  | "applied"
  | "cancelled";

export type Visibility = "company" | "restricted";
/** HRP-810: what the caller may do with a process - manage (the section's
 * roles), edit (the owner), read (everyone else who sees it). */
export type AccessLevel = "manage" | "edit" | "read";
export type RuleRoleCode = "manager" | "recruiter" | "hiring_manager" | "employee";
export const RULE_ROLE_CODES: RuleRoleCode[] = ["manager", "recruiter", "hiring_manager", "employee"];

/** HRP-810: one reason a user reads a restricted process. Exactly one
 * target is set; `label` is a position's title or an employee's name. */
export interface AccessRule {
  role_code: RuleRoleCode | null;
  position_id: string | null;
  employee_id: string | null;
  label?: string | null;
}

export interface AccessLogEntry {
  action: "owner_changed" | "visibility_changed" | "rule_added" | "rule_removed";
  actor_name: string | null;
  payload: Record<string, string | null> | null;
  created_at: string;
}

/** HRP-810: the owner of a process the way the shared employee line shows a
 * person; `active` = still with the company (on leave counts). */
export interface ContainerOwner {
  user_id: string;
  /** HRP-829 REDO: the card the name links to; null without a card. */
  employee_id?: string | null;
  name: string;
  position_title: string | null;
  status: string;
  active: boolean;
}

export interface ContainerAccess {
  visibility: Visibility;
  owner: ContainerOwner | null;
  rules: AccessRule[];
  history: AccessLogEntry[];
}

/** HRP-1197: an active employee as a candidate executor of a step, ranked
 * by `match_percent` - the share of the step's capabilities they hold; null
 * outside the reader's HR scope. */
export interface StepPerson {
  employee_id: string;
  name: string;
  email: string | null;
  position_title: string | null;
  /** HRP-913: the share of the step's capabilities assessments confirm. */
  match_percent: number | null;
  /** HRP-913: the position's grade matrix expects a capability no
   * assessment confirmed - shown, not counted in the percent. */
  expected?: boolean;
}

/** HRP-810: someone an editor of a process can name - owner, rule or
 * assignee. `assignable` = at work, so a step can be given to them. */
export interface ProcessPerson {
  employee_id: string;
  user_id: string;
  name: string;
  email: string | null;
  position_title: string | null;
  assignable: boolean;
}

export interface WorkContainer {
  id: string;
  tenant_id: string;
  type: ContainerType;
  title: string;
  description: string | null;
  goal: string | null;
  status: ContainerStatus;
  owner_id: string | null;
  /** HRP-810 REDO: the owner for the list's Owner column. */
  owner?: ContainerOwner | null;
  created_by_id: string | null;
  source: "manual" | "ai";
  catalog_version: string;
  gap_default_label: "hire" | "agency";
  visibility: Visibility;
  my_access: AccessLevel | null;
  /** HRP-862: the figures of the last computed coverage, for the list; null
   * until the coverage was opened once. A stored cache - read it defensively. */
  coverage_summary: CoverageListSummary | null;
  /** HRP-1313: the demo's prepared steps answer a breakdown of this text,
   * so it costs nothing. Answered for one container; null in the list,
   * which does not ask - "not known", not "no". */
  preset_breakdown?: boolean | null;
  created_at: string;
  updated_at: string;
}

export interface WorkStep {
  id: string;
  container_id: string;
  position: number;
  title: string;
  description: string | null;
  /** HRP-1280: the stage of the process the step belongs to; null on a
   * breakdown made before phases, which the map shows without headers. */
  phase: string | null;
  /** HRP-1281: the business function whose people the step is offered;
   * null - any department. Named by the breakdown, editable by hand. */
  subject_area: SubjectArea | null;
  responsibility: Responsibility;
  reversibility: Reversibility | null;
  /** W6: the model's estimate of the step's yearly hours, corrected by the
   * company; null on a hand-typed step and on breakdowns before v2work.v7. */
  hours_per_run: number | null;
  runs_per_year: number | null;
  output_type: OutputType;
  state: StepState;
  gap_label: "hire" | "agency" | null;
  notes: string | null;
  /** HRP-809: who does the step and who checks and signs it. */
  /** HRP-1197: everyone who does the step, earliest named first. */
  executor_employee_ids: string[];
  accountable_employee_id: string | null;
  /** HRP-861: percent of a reviewed step's hours that stays with the
   * checker; null is the default share. */
  review_human_share: number | null;
  /** HRP-863: the company's override of the computed mode and agent pack;
   * the pack by id (HRP-911) - the tenant's own may share a built-in code. */
  manual_mode: AutomationMode | null;
  manual_pack_id: string | null;
  /** HRP-1291 / HRP-1325: the bot the company put on the step; null - none
   * (no bot stands on a step unless one is put there). The backend always
   * sends it; optional for the step fixtures typed before it. */
  manual_agent_id?: string | null;
  /** HRP-1324: code does the step (set by the company, or when a new role
   * took its code bot off), and the code's name as shown ("Python") - a
   * label only; null - none typed. The backend always sends both; optional
   * for the step fixtures typed before them. */
  by_code?: boolean;
  code_name?: string | null;
  /** HRP-868: the step's own hourly rate; null falls back to the tenant's. */
  hourly_rate: number | null;
  primitive_codes: string[];
  capabilities: StepCapability[];
  created_at: string;
  updated_at: string;
}

/** HRP-776: one capability link with the model's case for it. `confidence`
 * is null for a code the company set by hand. */
export interface StepCapability {
  code: string;
  confidence: number | null;
  quote: string | null;
  confirmed: boolean;
}

/** Below this confidence an unconfirmed chip is shown as a suggestion and
 * the step's verdict as preliminary - mirrors coverage.TENTATIVE_BELOW. */
export const TENTATIVE_BELOW = 0.8;

export function isTentative(c: StepCapability): boolean {
  return c.confidence !== null && c.confidence < TENTATIVE_BELOW && !c.confirmed;
}

/** Bounds of the hours estimate - mirror work/models.py and the CHECKs.
 * Anything the backend accepts must leave the browser, so the mins may
 * not be narrower. */
export const HOURS_PER_RUN_MIN = 0.01;
export const HOURS_PER_RUN_MAX = 200;
export const RUNS_PER_YEAR_MIN = 1;
export const RUNS_PER_YEAR_MAX = 1_000_000;
/** HRP-1280: the longest phase name a step takes (schemas `PHASE_MAX`). */
export const PHASE_MAX = 80;
/** HRP-1324: the longest code name a step takes (schemas `CODE_NAME_MAX`). */
export const CODE_NAME_MAX = 200;

export type StepPatch = Partial<
  Pick<
    WorkStep,
    | "title"
    | "description"
    | "phase"
    | "subject_area"
    | "responsibility"
    | "reversibility"
    | "hours_per_run"
    | "runs_per_year"
    | "output_type"
    | "gap_label"
    | "notes"
    | "executor_employee_ids"
    | "accountable_employee_id"
    | "review_human_share"
    | "manual_mode"
    | "manual_pack_id"
    | "manual_agent_id"
    | "by_code"
    | "code_name"
    | "hourly_rate"
  >
>;

export interface DecompositionStep {
  title: string;
  description?: string | null;
  phase?: string | null;
  primitives: string[];
  responsibility: Responsibility;
  output_type: OutputType;
  hours_per_run?: number | null;
  runs_per_year?: number | null;
}

export interface DecompositionSession {
  id: string;
  container_id: string;
  status: SessionStatus;
  /** HRP-775: which of the two LLM calls is in flight while running. */
  phase: "splitting" | "classifying" | null;
  error_code: string | null;
  error_message: string | null;
  payload: { steps: DecompositionStep[] } | null;
  created_at: string;
  finished_at: string | null;
}

/** The capability catalog as `GET /primitives` returns it; the UI shows
 * `reference.primitive.{i18n_key}.label`, never the code. */
export interface Primitive {
  id: string;
  code: string;
  kind: "cognitive" | "boundary";
  i18n_key: string;
  sort_index: number;
}

// HRP-758 / HRP-759: coverage of a breakdown and its gaps. Wire types
// mirror the Coverage* / Gap* / HireNeed* schemas.
export type Verdict = "agent" | "human" | "gap" | "out_of_scope" | "unclassified";
export type AutomationMode =
  | "automatable"
  | "draft_then_review"
  | "review_required"
  | "blocked_judgment"
  | "blocked_physical";
export type GapLabel = "hire" | "agency";
/** W6 (§5.3): how well an agent does the step - its weakest capability. */
export type Quality = "no" | "draft" | "strong" | "better_than_human";

export interface CoveragePerson {
  employee_id: string;
  name: string;
  position: string | null;
  /** HRP-959: an assigned person stays on the step after going on leave or
   * leaving the company; the row shows the status. A match is active. */
  status?: string;
}

/** HRP-871: one competence of the matched person behind the step's
 * capabilities - confirmed by an assessment (`percent` reached the passing
 * score) or only expected by the grade matrix of their position. */
export interface CoverageGround {
  competence_id: string;
  title: string;
  /** HRP-1281: `below` - assessed under the passing score; it confirms
   * nothing, and a development plan can start from `assessment_id`. */
  state: "assessed" | "below" | "expected";
  percent: number | null;
  assessment_id?: string | null;
  /** The step's capabilities this competence covers. */
  codes: string[];
}

export type CoverageHuman = CoveragePerson & {
  /** `assigned` (HRP-809): named on the step by the company. A match is
   * always `assessed` (HRP-913): the grade alone names nobody. HRP-1281:
   * `developable` - of the step's area, assessed below the bar. */
  label: "assessed" | "assigned" | "developable";
  /** The step's capabilities the person does not hold; only an assigned
   * executor can have any. */
  missing_codes: string[];
  /** HRP-871: what the match stands on and the passing score it was held
   * against; none for an assigned executor. */
  passing_score?: number | null;
  grounds?: CoverageGround[];
  /** HRP-913, a candidate of the match: the mean assessed percent behind
   * the step's capabilities; the steps assigned to the person in every
   * process, and the steps of this one matched to them alone. */
  score?: number | null;
  load_assigned?: number | null;
  load_matched?: number | null;
};

/** The step's AI role and the bot that does it. */
export interface CoverageAgent {
  pack_id: string | null;
  pack_code: string | null;
  /** HRP-863: the company named this pack on the step. */
  pack_manual?: boolean;
  /** HRP-1325: the bot the company put on the step, and nobody else. */
  agent_id: string | null;
  agent_name: string | null;
  /** HRP-1291: the bot was put on this step by hand (`manual_agent_id`) -
   * since HRP-1325 every bot of a step is; the backend always sends it. */
  agent_manual?: boolean;
  /** HRP-1324: the bot's category in the registry; null without a bot. The
   * backend always sends it. */
  agent_category?: "chat" | "code" | "data" | "customer_outreach" | "image" | "agent" | "other" | null;
  /** HRP-1295: the bot has an active run report key - for every reader,
   * who sees no registry. The backend always sends it. */
  reporting?: boolean;
}

/** HRP-1295: how a reported run ended - the result went out, the draft went
 * to its checker, the input went to a person, the run broke. */
export type RunStatus = "done" | "handed_over" | "escalated" | "failed";
export const RUN_STATUSES: RunStatus[] = ["done", "handed_over", "escalated", "failed"];

/** HRP-1295: what the bots reported of a step - the last 30 days by
 * `finished_at`, against the plan for as long. */
export interface CoverageRuns {
  count_30d: number;
  /** `runs_per_year * 30 / 365`; null without runs a year. */
  plan_30d: number | null;
  /** Every status, zeros included. */
  by_status_30d: Record<RunStatus, number>;
  /** The last `finished_at` ever. */
  last_at: string;
  /** The bots that reported in 30 days when they are not just the step's. */
  reported_by: string[];
  /** The step's bot has a key and nothing came for 7 days. */
  silent: boolean;
}

/** HRP-1295: the hours the AI steps took off people in the last 30 days by
 * their reports, against the plan of the same steps; the backend's sums. */
export interface CoverageFact {
  freed: number;
  plan_freed: number;
  /** AI steps that reported in 30 days, of all of them. */
  steps_reporting: number;
  ai_steps: number;
}

/** HRP-1295: `POST /ai-workforce/agents/{id}/run-key` - the only answer
 * that carries the raw key. */
export interface RunKeyIssued {
  key: string;
  prefix: string;
  created_at: string;
}

/** HRP-1291: an active bot of the tenant with an AI role - the menu of a
 * step's bot (those of the step's `pack_id`). */
export interface CoverageBot {
  agent_id: string;
  name: string;
  pack_id: string;
  /** HRP-1325: the role's code, for its name next to a bot of another
   * role. The backend always sends it. */
  pack_code?: string | null;
}

export interface CoverageStep {
  step_id: string;
  position: number;
  title: string;
  /** HRP-1196: the step's description, the one the Steps tab shows. */
  description?: string | null;
  /** HRP-1280: the step's phase; null before phases. */
  phase?: string | null;
  /** HRP-1281: the business function its people come from. */
  subject_area?: SubjectArea | null;
  state: StepState;
  codes: string[];
  required_codes: string[];
  in_scope: boolean;
  mode: AutomationMode | null;
  /** HRP-863: `mode` is the company's override, not the computed one. */
  mode_manual?: boolean;
  /** Null for a step out of scope, which has no cognitive capability. */
  quality: Quality | null;
  verdict: Verdict;
  agent: CoverageAgent | null;
  /** HRP-1325: the company's bots that could be put on the step - ids of
   * `Coverage.bots`, in its order - offered while none stands on it and no
   * person is named to do it. The backend always sends it; optional for
   * the step fixtures typed before it. */
  fitting_bot_ids?: string[];
  /** The first of `executors`, or the person the match found when it found
   * exactly one. */
  human: CoverageHuman | null;
  human_backup: boolean;
  /** HRP-913: the first few the match found, in the executor picker's
   * order, and how many it found; several are listed instead of one name. */
  candidates?: CoverageHuman[];
  candidates_count?: number;
  /** HRP-1281: on a gap only - people of the step's area assessed below the
   * bar or on part of it, highest score first - the first few, and how many.
   * They do not close the step. */
  developable?: CoverageHuman[];
  developable_count?: number;
  /** HRP-1197: everyone the company named to do the step, by name. Read
   * through `stepExecutors` (coverage-outcome.tsx). */
  executors: CoverageHuman[];
  /** HRP-809: who checks and signs the step. */
  accountable: CoveragePerson | null;
  /** An agent drafts or needs review here, or somebody answers for the
   * step - and nobody is named to check it. */
  needs_accountable: boolean;
  gap_label: GapLabel | null;
  /** hours_per_run x runs_per_year; null when either is unset. */
  hours_per_year: number | null;
  /** The newest hire need of this step that still points at a vacancy or
   * a talent card. */
  hire_need: GapHireNeed | null;
  skill_status: SkillStatus;
  /** HRP-776: not accepted yet, or resting on an unconfirmed low-confidence code. */
  tentative: boolean;
  /** HRP-861: percent of the step's hours its checker keeps - the step's own
   * or the default; null outside the review bucket. */
  review_human_share: number | null;
  /** HRP-1206: the To do group the step is listed in; none when it is not. */
  todo?: GapKind | null;
  /** HRP-1295: null - no bot ever reported a run of the step. The backend
   * always sends it; optional for the step fixtures typed before it. */
  runs?: CoverageRuns | null;
  /** HRP-1323: the step still asks for its bot instruction - an AI step
   * without a ready one, unless its own bot reported a run in 30 days. The
   * backend's rule (`coverage.needs_instruction`), not repeated here. */
  needs_instruction?: boolean;
  /** HRP-1324: the step's flag and code name as stored, and whether code
   * does the step - the backend's rule (`coverage.compute`): an AI step with
   * the flag or a bot of the category `code`. The backend always sends them;
   * optional for the step fixtures typed before them. */
  by_code?: boolean;
  code_name?: string | null;
  code_does?: boolean;
}

export type SkillStatus = "none" | "generating" | "ready" | "failed";

// The modes in which an agent produces the work (coverage.CANDIDATE_MODES):
// the "moves to an agent" and the "moves to review" buckets.
export const CANDIDATE_MODES: AutomationMode[] = ["automatable", "draft_then_review", "review_required"];

export interface StepSkill {
  id: string;
  step_id: string;
  pack_id: string | null;
  status: "generating" | "ready" | "failed";
  skill_name: string | null;
  content: string | null;
  /** HRP-854: the failure's code; the UI renders it in the reader's locale
   * and falls back to `error_message` (en) on rows written before codes. */
  error_code: string | null;
  error_message: string | null;
  generated_at: string | null;
}

/** Yearly hours of the in-scope steps that carry an estimate, by bucket;
 * `unestimated` counts the in-scope steps without one. */
export interface CoverageHours {
  total: number;
  moves: number;
  to_review: number;
  stays: number;
  unestimated: number;
  /** HRP-861: `to_review` is the bucket before an agent drafts the work, this
   * is what its checkers keep after; `freed` = `moves` + the difference. */
  to_review_after: number;
  freed: number;
  /** HRP-862: hours of the steps an agent the tenant registered does today -
   * part of `total`, not a bucket of its own. */
  automated: number;
  /** HRP-1295: null while no AI step reported in 30 days; the list's summary
   * does not carry it. */
  fact_30d?: CoverageFact | null;
}

/** HRP-862: what the list page shows of a coverage - hours and shares only,
 * the same for every reader. `automated_share` is a percent of `hours.total`,
 * null whenever `shares` is - the list says no more than the process page.
 * Named apart from the `CoverageSummary` component, which renders neither. */
export interface CoverageListSummary {
  hours: CoverageHours;
  shares: { moves: number; to_review: number; stays: number } | null;
  automated_share: number | null;
  /** HRP-1280: how many steps, and the open To finish items - absent on a
   * summary stored before 2.7.2, until the process is opened again. */
  steps?: number;
  open?: Record<TodoKey, number>;
}

/** HRP-1280: the four To finish items, in the order the screen lists them
 * (and the list's Next picks the first open one).
 * `people` - put people on their steps; `checkers` - name who checks or
 * answers; `bots` - connect the company's bots; `instructions` - create the
 * bot instructions. The backend's `summary_of` counts the same four. */
export type TodoKey = "people" | "checkers" | "bots" | "instructions";
export const TODO_KEYS: TodoKey[] = ["checkers", "people", "bots", "instructions"];

/** HRP-868: the yearly money of the estimated steps - the same set as
 * `CoverageHours`, in the tenant's currency, summed by the backend over the
 * steps, each at its own rate or the tenant's. Never rebuilt here from hours
 * times a rate. `unpriced` counts the estimated steps with neither rate. */
export interface CoverageMoney {
  total: number;
  moves: number;
  to_review: number;
  to_review_after: number;
  stays: number;
  freed: number;
  unpriced: number;
}

/** How many in-scope steps sit at each quality (§5.3). */
export type CoverageQuality = Record<Quality, number>;

export interface Coverage {
  container_id: string;
  status: ContainerStatus;
  mapping_pending: boolean;
  candidate_step_ids: string[];
  /** Percentages of `hours` by bucket; null on a breakdown shorter than four
   * steps in scope, or while no candidate step carries an estimate. */
  shares: { moves: number; to_review: number; stays: number } | null;
  hours: CoverageHours;
  quality: CoverageQuality;
  /** The tenant's own hourly rate for the ROI in money; null until set. */
  hourly_rate: number | null;
  hourly_rate_currency: string | null;
  /** HRP-868: null while no estimated step has a rate - hours only, then. */
  money: CoverageMoney | null;
  /** HRP-861: the share a reviewed step falls back to - the backend's
   * constant, never restated here. */
  review_human_share_default: number;
  steps: CoverageStep[];
  /** HRP-1291: by name, for every reader of the process. The backend always
   * sends it; optional for the coverage fixtures typed before it. */
  bots?: CoverageBot[];
}

/** W6 (§5.10): the open kind of a step - nobody covers it, AI could take it
 * but is not set up yet, or people do it and nobody is assigned (HRP-1198).
 * HRP-1280: read into the To finish items (`process-lanes.ts`). */
export type GapKind = "no_owner" | "not_automated_yet" | "unassigned";

/** HRP-863: an agent pack visible to the tenant, as `GET /ai-workforce/packs`
 * returns it - what a step's agent can be set to by hand. */
export interface AgentPack {
  id: string;
  code: string;
  title_en: string;
  /** null for a built-in pack; set on the tenant's own. */
  tenant_id: string | null;
}

/** HRP-1199: an agent of the registry, as `/ai-workforce/agents` returns
 * it - the fields "I already use this" needs to offer it on another step
 * and to bind it there. */
export interface RegisteredAgent {
  id: string;
  name: string;
  pack_id: string | null;
  /** The role's code; the registry always sends it. */
  pack_code?: string | null;
  primitive_overrides: { code: string; mode: "add" | "remove" }[];
  effective_primitive_codes: string[];
}

/** The hire need a step was handed to. HRP-801: `talent_card_id` is the
 * vacancy's talent-market twin while it exists - "look inside first" lands
 * there. */
export interface GapHireNeed {
  id: string;
  vacancy_id: string | null;
  label: GapLabel;
  talent_card_id: string | null;
}

export interface HireNeed {
  id: string;
  container_id: string;
  vacancy_id: string | null;
  step_ids: string[];
  label: GapLabel;
  created_at: string;
  /** HRP-801: null when "look inside first" could not post the draft. */
  talent_card_id: string | null;
}

/** HRP-801: the process a vacancy or its talent card was opened from;
 * `can_open` - the reader may open its coverage. */
export interface HireNeedOrigin {
  container_id: string;
  type: ContainerType;
  title: string;
  can_open: boolean;
}

/** 409 on apply: the draft would delete steps with a ready SKILL.md or the
 * company's own edits. `force` applies anyway. */
export const APPLY_WOULD_DISCARD = "work_apply_would_discard";

export const DECOMPOSITION_ACTION = "work_decomposition.start";
export const SKILL_ACTION = "work_skill.generate";
export const RECLASSIFY_ACTION = "work_step.reclassify";
const ACTIVE_SESSION_STATUSES: SessionStatus[] = ["pending", "running"];

export function isSessionRunning(s: DecompositionSession | null): boolean {
  return s !== null && ACTIVE_SESSION_STATUSES.includes(s.status);
}

export const workApi = {
  // ponytail: one page at the API ceiling; add paging when a workspace
  // approaches 200 breakdowns.
  listContainers: (type?: ContainerType) =>
    api.get<{ items: WorkContainer[]; total: number }>(
      `/work/containers?limit=200${type ? `&type=${type}` : ""}`,
    ),
  getContainer: (id: string) => api.get<WorkContainer>(`/work/containers/${id}`),
  createContainer: (body: {
    type: ContainerType;
    title: string;
    description: string;
    goal?: string | null;
  }) => api.post<WorkContainer>("/work/containers", body),
  updateContainer: (
    id: string,
    body: Partial<Pick<WorkContainer, "title" | "description" | "goal">> & {
      /** HRP-1286: `draft` on an archived container restores it - read the
       * status it came back to (`draft` or `active`) off the answer. */
      status?: "draft" | "archived";
      owner_id?: string | null;
    },
  ) => api.patch<WorkContainer>(`/work/containers/${id}`, body),
  deleteContainer: (id: string) => api.delete<void>(`/work/containers/${id}`),
  accept: (id: string) => api.post<WorkContainer>(`/work/containers/${id}/accept`),
  getAccess: (id: string) => api.get<ContainerAccess>(`/work/containers/${id}/access`),
  listPeople: (id: string) => api.get<ProcessPerson[]>(`/work/containers/${id}/people`),
  stepPeople: (stepId: string) => api.get<StepPerson[]>(`/work/steps/${stepId}/people`),
  setAccess: (id: string, body: { visibility: Visibility; rules: AccessRule[] }) =>
    api.put<ContainerAccess>(`/work/containers/${id}/access`, body),

  listSteps: (containerId: string) =>
    api.get<WorkStep[]>(`/work/containers/${containerId}/steps`),
  createStep: (containerId: string, body: { title: string }) =>
    api.post<WorkStep>(`/work/containers/${containerId}/steps`, body),
  updateStep: (id: string, body: StepPatch) =>
    api.patch<WorkStep>(`/work/steps/${id}`, body),
  deleteStep: (id: string) => api.delete<void>(`/work/steps/${id}`),
  reorderSteps: (containerId: string, stepIds: string[]) =>
    api.put<WorkStep[]>(`/work/containers/${containerId}/steps/order`, {
      step_ids: stepIds,
    }),
  setStepPrimitives: (id: string, codes: string[]) =>
    api.put<WorkStep>(`/work/steps/${id}/primitives`, { codes }),
  // HRP-775: one classification call with the company's comment in
  // context; replaces the step's capabilities, responsibility and output.
  reclassifyStep: (id: string, comment: string) =>
    api.post<WorkStep>(`/work/steps/${id}/reclassify`, { comment }),
  // HRP-776: the company vouches for a code the model was unsure of, or
  // drops one code - the other chips are untouched either way.
  confirmCapability: (id: string, code: string) =>
    api.post<WorkStep>(`/work/steps/${id}/primitives/${encodeURIComponent(code)}/confirm`),
  removeCapability: (id: string, code: string) =>
    api.delete<WorkStep>(`/work/steps/${id}/primitives/${encodeURIComponent(code)}`),

  listPrimitives: () => api.get<Primitive[]>("/primitives"),

  getCoverage: (containerId: string) =>
    api.get<Coverage>(`/work/containers/${containerId}/coverage`),
  createHireNeed: (
    containerId: string,
    body: {
      step_ids: string[];
      label: GapLabel;
      /** Search inside the company before the vacancy goes out (§5.9). */
      internal_search_allowed?: boolean;
      title?: string;
      division_id?: string;
    },
  ) => api.post<HireNeed>(`/work/containers/${containerId}/gaps/hire-need`, body),
  // HRP-801: "Based on {process}" on a vacancy and on its talent card.
  vacancyOrigin: (vacancyId: string) =>
    api.get<HireNeedOrigin | null>(`/work/origin/vacancies/${vacancyId}`),
  talentCardOrigin: (cardId: string) =>
    api.get<HireNeedOrigin | null>(`/work/origin/talent-cards/${cardId}`),

  generateSkill: (stepId: string) => api.post<StepSkill>(`/work/steps/${stepId}/skill`),
  getSkill: (stepId: string) => api.get<StepSkill>(`/work/steps/${stepId}/skill`),
  downloadSkill: (stepId: string) => api.fetchBlob(`/work/steps/${stepId}/skill/download`),
  // HRP-866: every ready SKILL.md of the steps an agent takes plus a README, one zip.
  downloadAgentBundle: (containerId: string) =>
    api.fetchBlob(`/work/containers/${containerId}/agent-bundle`),
  // O8-b: "I already use this" registers an agent of the matched pack in
  // the (otherwise headless) AI workforce registry.
  registerAgent: (body: { name: string; pack_id: string }) =>
    api.post<{ id: string }>("/ai-workforce/agents", body),
  listPacks: () => api.get<AgentPack[]>("/ai-workforce/packs"),
  // HRP-1199: the agents named before, offered on the next step; picking
  // one puts it on the step (HRP-1325) rather than registering it twice.
  listAgents: () =>
    api.get<{ items: RegisteredAgent[]; total: number }>(
      "/ai-workforce/agents?is_active=true&limit=200",
    ),
  // HRP-1295: the bot's run report key - a new one revokes the one before.
  issueRunKey: (agentId: string) => api.post<RunKeyIssued>(`/ai-workforce/agents/${agentId}/run-key`),
  revokeRunKey: (agentId: string) => api.delete<void>(`/ai-workforce/agents/${agentId}/run-key`),

  startDecomposition: (containerId: string) =>
    api.post<DecompositionSession>("/work/decomposition/sessions", {
      container_id: containerId,
    }),
  latestDecomposition: (containerId: string) =>
    api.get<DecompositionSession | null>(
      `/work/containers/${containerId}/decomposition/latest`,
    ),
  // `force` overrides the 409 the backend answers when the apply would
  // delete a step with a ready SKILL.md or one the company edited.
  applyDecomposition: (sessionId: string, idempotencyKey: string, force = false) =>
    api.post<{ created_steps: string[]; container_id?: string | null }>(
      `/work/decomposition/sessions/${sessionId}/apply${force ? "?force=true" : ""}`,
      { idempotency_key: idempotencyKey },
    ),
  cancelDecomposition: (sessionId: string) =>
    api.delete<DecompositionSession>(`/work/decomposition/sessions/${sessionId}`),
};
