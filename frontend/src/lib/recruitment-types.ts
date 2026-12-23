// HRP-181 REDO Stage 4 — canonical recruitment types.
//
// Mirrors backend/app/modules/recruitment/schemas.py shapes used by the
// new candidate flow (FR-04, FR-08, FR-09, FR-17, FR-18, FR-23). Do not
// re-export legacy `Candidate` / `VacancyCandidate` shapes from
// `./types.ts` here — those go away in Stage 5.

// HRP-710: the label resolvers below share the one helper, which lives
// with the frontend-owned enum labels.
import { asIs, deSlugged, labelResolver } from "./enum-labels";

export type AiVerdict =
  | "pending"
  | "recommended"
  | "needs_check"
  | "not_recommended";

export type AiReadiness =
  | "none"
  | "resume_only"
  // HRP-681 — interviewed without a resume on file. Analysis is
  // possible (the resume is an optional prompt input), so this is not
  // the same as "none".
  | "transcript_only"
  | "resume_and_transcript";

export type StageType =
  | "active"
  | "terminal_positive"
  | "terminal_negative"
  | "terminal_neutral";

export interface VacancyStage {
  id: string;
  tenant_id: string | null;
  vacancy_id: string | null;
  name: string;
  code: string;
  sort_order: number;
  is_terminal: boolean;
  stage_type: StageType;
  color: string | null;
}

export interface VacancyStageReplaceItem {
  id?: string | null;
  name: string;
  code: string;
  sort_order: number;
  stage_type: StageType;
  color: string | null;
}

export interface DivergentCompetencePreview {
  competence_id: string;
  competence_name: string;
  manager_score: number | null;
  ai_score: number | null;
}

/** HRP-727 — the round a Manager score was computed from, resolved per
 * request by the backend so a tooltip can name it. */
export interface ManagerScoreRoundRef {
  id: string;
  type: "pre_interview" | "interview" | "final";
  round_number: number | null;
}

/** HRP-1322 — where a candidacy stands in the decisions queue. Computed
 * by the backend (`candidate_service.decision_status`); the client only
 * names and colours it. */
export type DecisionStatus =
  | "rejected"
  | "hired"
  | "hired_score_missing"
  // A neutral ending - the candidate withdrew: closed, not rejected.
  | "closed"
  | "needs_evidence"
  | "needs_decision"
  | "scores_diverge"
  | "aligned";

export interface CandidateVacancyEnrichedRow {
  id: string;
  candidate_id: string;
  vacancy_id: string;
  candidate_name: string;
  // HRP-663 — this candidate already works here (their Person row maps
  // to a User with an Employee profile in this tenant).
  is_employee?: boolean;
  last_position: string | null;
  years_of_experience: number | null;
  stage_id: string | null;
  stage: VacancyStage | null;
  status: string;
  manager_score: number | null;
  // HRP-727 — which round that score came from, for its tooltip.
  manager_score_round?: ManagerScoreRoundRef | null;
  ai_score: number | null;
  // HRP-274 — ``ai_score`` rebased onto [0..1] against the tenant's
  // active ScaleConfig. ``null`` when no analysis has completed or the
  // tenant has no scale yet. Drives the candidates-table normalized
  // toggle.
  ai_score_normalized?: number | null;
  score_divergence: boolean;
  // HRP-267 — Compact-matrix aggregates per candidate, tenant-threshold
  // aware. ``manager_percent`` / ``ai_percent`` are 0..100 (or null
  // when nothing has been scored on that side); ``divergence_count`` is
  // the number of cells where |Δ| ≥ tenant divergence_threshold;
  // ``divergence_top`` previews up to 5 of those cells for tooltips.
  manager_percent?: number | null;
  ai_percent?: number | null;
  divergence_count?: number;
  // HRP-507 REDO — the M in the Divergence chip's "N/M": competences in
  // the vacancy profile.
  profile_competence_count?: number;
  divergence_top?: DivergentCompetencePreview[];
  ai_readiness: AiReadiness;
  ai_verdict: AiVerdict;
  ai_verdict_summary: string | null;
  ai_key_strength: string | null;
  ai_key_risk: string | null;
  ai_risk_mitigation: string | null;
  // HRP-204 — mode of the active AIAnalysisRun. null when no run has
  // completed yet (verdict will be ``pending``).
  ai_analysis_mode?: "resume_only" | "full" | null;
  ai_data_completeness?: string | null;
  // HRP-493 — an analysis is queued or running for this pair. Derived
  // per request by the backend; drives the "Analyzing…" state of the
  // AI VERDICT column, which ``ai_verdict === "pending"`` alone cannot
  // distinguish from "nothing has been analysed yet".
  ai_analysis_in_progress?: boolean;
  // HRP-1322 — the queue status, the resume it asks for, and the overall
  // AI score on the vacancy scale (`scale_min`..`scale_max`), the units the
  // manager's score is typed and compared in.
  decision_status: DecisionStatus;
  // What a `needs_evidence` row waits for: the resume, or - with the
  // manager's score in - the AI analysis to compare it with.
  evidence_missing?: "resume" | "ai_analysis" | null;
  has_resume: boolean;
  // A live manager-assessment round exists: the Manager score is the
  // round's, and the short dialog gives way to it (the PATCH refuses).
  has_manager_round: boolean;
  // The two overall scores sit the threshold apart - one half of
  // `score_divergence`; the other is `divergence_count`.
  overall_divergence: boolean;
  ai_score_on_scale?: number | null;
  scale_min?: number | null;
  scale_max?: number | null;
  // `manager_score` in "% of scale": the Manager column sorts a score typed
  // into the short dialog (no competence cell, no `manager_percent`) by it.
  manager_score_percent?: number | null;
  version: number;
  added_at: string;
}

/** HRP-1322 — `GET /recruitment/search`. */
export interface RecruitmentSearchVacancy {
  id: string;
  title: string;
  status: string;
  position_title: string | null;
  division_name: string | null;
}

export interface RecruitmentSearchPerson {
  candidate_id: string;
  candidate_name: string;
  source: "name" | "resume" | "transcript";
  snippet: string | null;
  vacancy_id: string | null;
  vacancy_title: string | null;
}

export interface RecruitmentSearchResult {
  vacancies: RecruitmentSearchVacancy[];
  /** The group was cut at the server's limit: narrow the query. */
  vacancies_truncated: boolean;
  people: RecruitmentSearchPerson[];
  people_truncated: boolean;
}

export interface CandidateCanonical {
  id: string;
  tenant_id: string;
  full_name: string;
  // HRP-663 — see CandidateVacancyEnrichedRow.is_employee.
  is_employee?: boolean;
  email: string | null;
  phone: string | null;
  linkedin_url: string | null;
  location: string | null;
  current_position: string | null;
  years_of_experience: number | null;
  source: string | null;
  notes: string | null;
  parsed_resume_jsonb: ParsedResumePayload | null;
  archived_at: string | null;
  created_at: string;
  updated_at: string;
}

export interface CandidateVacancyApplication {
  cv_id: string;
  vacancy_id: string;
  vacancy_title: string | null;
  // HRP-836: the card's blocks go read-only per vacancy status.
  vacancy_status?: string | null;
  stage_id: string | null;
  stage_name: string | null;
  stage_type: StageType | null;
  status: string;
  manager_score: number | null;
  // HRP-727 — which round that score came from, for its tooltip.
  manager_score_round?: ManagerScoreRoundRef | null;
  ai_score: number | null;
  ai_verdict: AiVerdict;
  ai_verdict_summary: string | null;
  // HRP-204 — mode of the active AI analysis run; null when nothing
  // has completed yet.
  ai_analysis_mode?: "resume_only" | "full" | null;
  ai_data_completeness?: string | null;
  added_at: string;
}

export interface CandidateFileSummary {
  id: string;
  file_type: string;
  original_filename: string;
  mime_type: string;
  file_size: number;
  parse_status: string;
  created_at: string;
}

export interface CandidateCanonicalCard extends CandidateCanonical {
  vacancy_applications: CandidateVacancyApplication[];
  candidate_files: CandidateFileSummary[];
}

// ---------------------------------------------------------------------------
// Bulk-resume flow shapes — match Stage 3 endpoints exactly.
// ---------------------------------------------------------------------------

export interface BulkResumeAck {
  file_id: string;
  original_filename: string;
  mime_type: string;
  file_size: number;
  parse_status: string;
}

export interface ResumeParseStatusItem {
  file_id: string;
  parse_status: string;
  original_filename: string;
  full_name: string | null;
  email: string | null;
  last_position: string | null;
  error: string | null;
}

export interface ResumeParseStatusResponse {
  counts: Record<string, number>;
  files: ResumeParseStatusItem[];
}

export interface ResumeDedupPreviewItem {
  file_id: string;
  parsed_email: string | null;
  existing_candidate_id: string | null;
  existing_candidate_full_name: string | null;
  /** HRP-830 REDO: the email belongs to a candidate the caller cannot
   *  reach - flagged without naming them; a recruiter or HR attaches them. */
  duplicate_elsewhere?: boolean;
}

export interface BatchFinalizeFile {
  file_id: string;
  link_candidate_id?: string | null;
}

export interface BatchFinalizeResponse {
  created: Array<{
    file_id: string;
    candidate_id: string;
    candidate_vacancy_id: string;
    full_name: string;
  }>;
  linked: Array<{
    file_id: string;
    candidate_id: string;
    candidate_vacancy_id: string;
    full_name: string;
  }>;
  skipped: Array<{
    file_id: string;
    reason: string;
    existing_candidate_id?: string;
    email?: string;
  }>;
}

export interface ManualCandidatePayload {
  full_name: string;
  email?: string | null;
  phone?: string | null;
  linkedin_url?: string | null;
  location?: string | null;
  current_position?: string | null;
  years_of_experience?: number | null;
  source?: string | null;
  notes?: string | null;
  link_candidate_id?: string | null;
}

export interface ManualCandidateResponse extends CandidateCanonical {
  candidate_vacancy_id: string;
  etag: string;
}

// ---------------------------------------------------------------------------
// Parsed resume payload — shape produced by the Stage 3 LLM extractor.
// Read-only on the candidate card in Stage 4; per-section editing lands
// in Stage 5.
// ---------------------------------------------------------------------------

export interface ParsedResumeExperience {
  /** Canonical job title field emitted by the LLM parser (Stage 3). */
  position?: string | null;
  /** Legacy alias kept for back-compat with pre-Stage 5 payloads. */
  title?: string | null;
  /**
   * Mirror of ``position`` written alongside it by the parser so older
   * consumers (interview prompt builder, indicator-coverage check) keep
   * resolving the role name.
   */
  role?: string | null;
  company?: string | null;
  start_date?: string | null;
  end_date?: string | null;
  description?: string | null;
}

export interface ParsedResumeEducation {
  institution?: string | null;
  degree?: string | null;
  field?: string | null;
  start_date?: string | null;
  end_date?: string | null;
}

export interface ParsedResumeLanguage {
  name?: string | null;
  level?: string | null;
}

export interface ParsedResumeCertificate {
  name?: string | null;
  issuer?: string | null;
  issued_at?: string | null;
}

export interface ParsedResumePayload {
  full_name?: string | null;
  first_name?: string | null;
  last_name?: string | null;
  summary?: string | null;
  current_position?: string | null;
  years_of_experience?: number | null;
  location?: string | null;
  contacts?: {
    email?: string | null;
    phone?: string | null;
    linkedin?: string | null;
    location?: string | null;
  } | null;
  experience?: ParsedResumeExperience[];
  education?: ParsedResumeEducation[];
  skills?: string[];
  languages?: ParsedResumeLanguage[];
  certificates?: ParsedResumeCertificate[];
}

// ---------------------------------------------------------------------------
// Bulk-upload UI limits (mirror backend MAX_BULK_RESUME_FILES /
// MAX_BULK_RESUME_BYTES). Single source of truth so client validation
// matches the server's 413 boundary.
// ---------------------------------------------------------------------------

export const BULK_UPLOAD_MAX_FILES = 50;
export const BULK_UPLOAD_MAX_FILE_BYTES = 10 * 1024 * 1024;
// Single-batch total cap mirrors backend ``MAX_BULK_TOTAL_BYTES``.
export const BULK_UPLOAD_MAX_TOTAL_BYTES = 100 * 1024 * 1024;
export const BULK_UPLOAD_ACCEPT = ".pdf,.docx";
export const BULK_UPLOAD_ALLOWED_MIME = new Set<string>([
  "application/pdf",
  "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
]);

// ---------------------------------------------------------------------------
// HRP-204: resume-only / full / top-up AI analysis runs.
// ---------------------------------------------------------------------------

export type AiAnalysisMode = "resume_only" | "full";

export type AiAnalysisRunStatus =
  | "pending"
  | "processing"
  | "completed"
  | "failed"
  // HRP-270: operator-initiated cancel of an in-flight run.
  | "cancelled";

// HRP-270: pipeline stage taxonomy. Resume-only mode greys
// ``process_findings`` + ``citations`` with a "skipped" reason.
export type AiAnalysisStage =
  | "pre_check"
  | "competences"
  | "blind_spots"
  | "process_findings"
  | "citations"
  | "verdict";

export const AI_ANALYSIS_STAGES: readonly AiAnalysisStage[] = [
  "pre_check",
  "competences",
  "blind_spots",
  "process_findings",
  "citations",
  "verdict",
] as const;

// HRP-476 (i18n F2): the stage wording lives in the `recruitment` i18n
// namespace — this map only owns the stage → key relation, the in-flight
// card resolves it with its own `t` (same shape as `lib/assessment-status.ts`).
export const AI_ANALYSIS_STAGE_LABEL_KEYS: Record<AiAnalysisStage, string> = {
  pre_check: "aiStagePreCheck",
  competences: "aiStageCompetences",
  blind_spots: "aiStageBlindSpots",
  process_findings: "aiStageProcessFindings",
  citations: "aiStageCitations",
  verdict: "aiStageVerdict",
};

/** Translated pipeline-stage label with a raw-code fallback. */
export const aiAnalysisStageLabel = labelResolver(
  AI_ANALYSIS_STAGE_LABEL_KEYS,
  asIs,
);

// HRP-550: the verdict → i18n key relation is owned here so every surface
// that shows a verdict resolves the same wording. It used to live inside
// `ai-verdict-badge` alone (HRP-493), which is why the AI Insights pill and
// the run history still printed the raw wire code with the underscores
// swapped for spaces.
export const AI_VERDICT_LABEL_KEYS: Record<AiVerdict, string> = {
  pending: "verdictPending",
  recommended: "verdictRecommended",
  needs_check: "verdictNeedsCheck",
  not_recommended: "verdictNotRecommended",
};

/**
 * Translated verdict label.
 *
 * A verdict outside the union can only come from a backend that grew a new
 * code, so the fallback de-slugs it rather than printing the wire form —
 * "escalated_to_lead" reads better than the raw token while the catalogs
 * catch up.
 */
export const aiVerdictLabel = labelResolver(AI_VERDICT_LABEL_KEYS, deSlugged);

// HRP-550: mirrors the backend Literal on ``recommendation_for_next_step``
// (``prompts_interview.py``) — keep the four codes in sync.
export type AiNextStep =
  | "schedule_interview"
  | "second_interview"
  | "final_decision"
  | "reject";

export const AI_NEXT_STEP_LABEL_KEYS: Record<AiNextStep, string> = {
  schedule_interview: "aiInsightsNextStepScheduleInterview",
  second_interview: "aiInsightsNextStepSecondInterview",
  final_decision: "aiInsightsNextStepFinalDecision",
  reject: "aiInsightsNextStepReject",
};

/** Translated next-step recommendation with a raw-code fallback. */
export const aiNextStepLabel = labelResolver(AI_NEXT_STEP_LABEL_KEYS, asIs);

// HRP-579 review fix: the analysis verdict is the same flat
// ``recommended | needs_check | not_recommended`` enum every other AI
// surface shows (``Verdict`` in prompts_interview.py) — it resolves
// through `aiVerdictLabel` above. The previous hire/consider/reject map
// mirrored a vocabulary the backend never emitted.

// HRP-579: mirrors ``ProcessFinding.finding_type`` (prompts_interview.py).
export type ProcessFindingType =
  | "bias"
  | "leading_question"
  | "emotional_pressure"
  | "overloaded_question"
  | "too_detailed";

export const PROCESS_FINDING_LABEL_KEYS: Record<ProcessFindingType, string> = {
  bias: "processFindingBias",
  leading_question: "processFindingLeadingQuestion",
  emotional_pressure: "processFindingEmotionalPressure",
  overloaded_question: "processFindingOverloadedQuestion",
  too_detailed: "processFindingTooDetailed",
};

/** Translated interview process finding type with a de-slugged fallback. */
export const processFindingLabel = labelResolver(
  PROCESS_FINDING_LABEL_KEYS,
  deSlugged,
);

// HRP-579: mirrors ``RedFlag.flag_type`` (prompts_interview.py).
export type RedFlagType =
  | "contradiction"
  | "resume_inconsistency"
  | "evasion"
  | "exaggeration_risk";

export const RED_FLAG_LABEL_KEYS: Record<RedFlagType, string> = {
  contradiction: "redFlagContradiction",
  resume_inconsistency: "redFlagResumeInconsistency",
  evasion: "redFlagEvasion",
  exaggeration_risk: "redFlagExaggerationRisk",
};

/** Translated interview red-flag type with a de-slugged fallback. */
export const redFlagLabel = labelResolver(RED_FLAG_LABEL_KEYS, deSlugged);

// HRP-579: mirrors ``InterviewQuestionSet.generation_mode`` (models.py).
export type QuestionSetGenerationMode =
  | "initial"
  | "regenerated"
  | "dynamic_next"
  | "manual";

export const QUESTION_SET_GENERATION_MODE_LABEL_KEYS: Record<
  QuestionSetGenerationMode,
  string
> = {
  initial: "questionSetsModeInitial",
  regenerated: "questionSetsModeRegenerated",
  dynamic_next: "questionSetsModeDynamicNext",
  manual: "questionSetsModeManual",
};

/** Translated question-set generation mode with a de-slugged fallback. */
export const questionSetGenerationModeLabel = labelResolver(
  QUESTION_SET_GENERATION_MODE_LABEL_KEYS,
  deSlugged,
);

// HRP-669: shared lifecycle-status resolvers. Every recruitment surface
// labels a status code through one of these instead of printing the wire
// value; an unknown code keeps rendering raw (`asIs`), same contract as
// `lib/enum-labels.ts`.

/** ``Interview.status`` lifecycle codes. */
const INTERVIEW_STATUS_LABEL_KEYS: Record<string, string> = {
  scheduled: "interviewStatusScheduled",
  uploading: "interviewStatusUploading",
  uploaded: "interviewStatusUploaded",
  upload_failed: "interviewStatusUploadFailed",
  archived: "interviewStatusArchived",
  completed: "interviewStatusCompleted",
};

export const interviewStatusLabel = labelResolver(
  INTERVIEW_STATUS_LABEL_KEYS,
  asIs,
);

/**
 * Generic background-pipeline codes — transcription/analysis columns and
 * GDPR export requests share this vocabulary.
 */
const PROCESSING_STATUS_LABEL_KEYS: Record<string, string> = {
  pending: "processingStatusPending",
  processing: "processingStatusProcessing",
  completed: "processingStatusCompleted",
  failed: "processingStatusFailed",
  not_started: "processingStatusNotStarted",
};

export const processingStatusLabel = labelResolver(
  PROCESSING_STATUS_LABEL_KEYS,
  asIs,
);

/**
 * ``CandidateFile.parse_status`` — reuses the add-candidate dialog's
 * wording so the files card and the import modal never disagree.
 */
const PARSE_STATUS_LABEL_KEYS: Record<string, string> = {
  pending: "addCandidateStatusQueued",
  processing: "addCandidateStatusParsing",
  completed: "addCandidateStatusParsed",
  failed: "addCandidateStatusFailed",
};

export const parseStatusLabel = labelResolver(PARSE_STATUS_LABEL_KEYS, asIs);

/** ``CandidateFile.file_type`` — only ``resume`` is ever written today. */
const FILE_TYPE_LABEL_KEYS: Record<string, string> = {
  resume: "fileTypeResume",
};

export const fileTypeLabel = labelResolver(FILE_TYPE_LABEL_KEYS, asIs);

/**
 * Raw competence-assessment codes inside ``analysis_data`` (the LLM
 * Literal in prompts_interview.py). ``assessed``/``not_covered`` share
 * wording with the post-normalization canvas statuses.
 */
const COMPETENCE_ASSESSMENT_STATUS_LABEL_KEYS: Record<string, string> = {
  assessed: "canvasAiStatusReady",
  not_covered: "canvasAiStatusNotCovered",
  insufficient: "analysisCompetenceStatusInsufficient",
};

export const competenceAssessmentStatusLabel = labelResolver(
  COMPETENCE_ASSESSMENT_STATUS_LABEL_KEYS,
  asIs,
);

// HRP-271: verbatim resume quote anchored to a parsed-resume section.
// Mirrors backend ``ResumeExcerptRead`` (schemas.py) — keep the section
// union and field names in sync.
export type ResumeExcerptSection =
  | "experience"
  | "education"
  | "skills"
  | "projects"
  | "summary";

export interface ResumeExcerpt {
  section: ResumeExcerptSection;
  excerpt_text: string;
  source_company: string | null;
  source_period: string | null;
}

export interface AiAnalysisRun {
  id: string;
  candidate_vacancy_id: string;
  mode: AiAnalysisMode;
  status: AiAnalysisRunStatus;
  data_completeness: "partial" | "full" | "insufficient" | null;
  interview_id: string | null;
  verdict: string | null;
  verdict_summary: string | null;
  key_strength: string | null;
  key_risk: string | null;
  risk_mitigation: string | null;
  recommendation_for_next_step: string | null;
  ai_score: number | null;
  vacancy_profile_version: number | null;
  archived_at: string | null;
  replaced_by_id: string | null;
  supersedes_id: string | null;
  created_by_id: string | null;
  created_at: string;
  updated_at: string;
  // HRP-270: per-stage progress + cancel bookkeeping.
  current_stage: AiAnalysisStage | null;
  cancelled_at: string | null;
  cancelled_by_id: string | null;
  // HRP-271: backend-extracted resume citations (resume-only mode only;
  // ``null`` for full mode or when no excerpts were produced). The raw
  // ``analysis_data`` payload is intentionally kept server-side so
  // role-filtered fields (red flags, process findings) don't leak.
  resume_excerpts: ResumeExcerpt[] | null;
  // HRP-272: True when the candidate uploaded a fresh resume after this
  // run was enqueued. Resume-only mode only; legacy rows without a
  // stamped snapshot hash and full-mode runs stay False.
  resume_outdated: boolean;
  // HRP-685: the data the run was based on, derived server-side through
  // the same rule as the candidates table's AI DATA column. A full run
  // made without a resume reads ``transcript_only`` here while ``mode``
  // still says ``full``.
  readiness?: AiReadiness;
  // HRP-992: the code of the pre-check gate that stopped this run
  // (failed status), worded by `analysisFailureText`; null otherwise.
  rejection_code?: string | null;
  // HRP-992: a full run analysed without the resume, which the pre-check
  // judged not to be one - a warning, not a failure.
  resume_skipped?: boolean;
}

/** HRP-685 — what the chip next to a verdict says the analysis was based on. */
export type AiAnalysisBasis = "resume_only" | "transcript_only" | "full";

/**
 * ``mode`` alone overstates a full run made without a resume as "full"
 * (its tooltip promises "resume and interview transcript"). The mode
 * names the prompt that ran; ``readiness`` names the inputs it had.
 * Resume-only runs had a resume by definition, so readiness is only
 * consulted for full runs.
 */
export function aiAnalysisBasis(
  mode: AiAnalysisMode | null | undefined,
  readiness: AiReadiness | null | undefined,
): AiAnalysisBasis | null {
  if (mode === "resume_only") return "resume_only";
  if (mode === "full") {
    return readiness === "transcript_only" ? "transcript_only" : "full";
  }
  return null;
}

// HRP-271: trivial accessor kept for symmetry with the prior shape and
// to centralise the "full-mode runs have no citations" rule.
export function extractResumeExcerpts(run: AiAnalysisRun): ResumeExcerpt[] {
  if (run.mode !== "resume_only") return [];
  return run.resume_excerpts ?? [];
}

export interface TopupEligibility {
  eligible: boolean;
  reason: string | null;
  active_run_id: string | null;
  interview_id: string | null;
  // HRP-269 — id of the latest transcribed interview for this
  // candidate-vacancy pair. Independent of ``eligible`` (which only
  // covers the top-up baseline path) so the candidate-card split-button
  // can offer a direct ``Resume + interview`` run.
  transcribed_interview_id: string | null;
  age_days: number | null;
  window_days: number | null;
  stored_version: number | null;
  current_version: number | null;
  // HRP-489 / HRP-492 — staleness of the active run, populated on every
  // branch (independent of ``eligible``). AI Insights renders a single
  // banner; ``analysisStalenessKind`` owns the priority order.
  active_run_mode?: "resume_only" | "full" | null;
  resume_outdated?: boolean;
  profile_outdated?: boolean;
  analysis_expired?: boolean;
  transcript_outdated?: boolean;
  // Full mode only — the transcript a fresh 40-cr run would analyse.
  newer_transcribed_interview_id?: string | null;
}

/**
 * HRP-493 — what the AI VERDICT column renders for one row.
 *
 * ``ai_verdict === "pending"`` covers two states a recruiter must tell
 * apart: an analysis is running (wait) and none has ever run (press
 * Analyze). "none" readiness means there is not even a resume, so no
 * analysis is possible yet.
 */
export type AiVerdictCellState = "analyzing" | "no-analysis" | "verdict";

export function aiVerdictCellState(args: {
  verdict: AiVerdict;
  readiness?: AiReadiness;
  inProgress?: boolean;
}): AiVerdictCellState {
  if (args.inProgress) return "analyzing";
  if (args.verdict === "pending" && args.readiness === "none") {
    return "no-analysis";
  }
  return "verdict";
}

/** HRP-489 / HRP-492 — which staleness banner AI Insights shows. */
export type AnalysisStalenessKind =
  | "resume"
  | "profile"
  | "expired"
  | "transcript"
  | null;

/**
 * Banner priority, pinned by the tickets: a changed resume beats
 * changed competences, which beats an expired window. A newer
 * transcript comes last — it is the narrowest signal and the only one
 * whose fix is a full re-run rather than any analyze mode.
 */
export function analysisStalenessKind(
  eligibility: TopupEligibility | null,
): AnalysisStalenessKind {
  if (!eligibility) return null;
  if (eligibility.resume_outdated) return "resume";
  if (eligibility.profile_outdated) return "profile";
  if (eligibility.analysis_expired) return "expired";
  if (eligibility.transcript_outdated) return "transcript";
  return null;
}

/**
 * HRP-489 (REDO) — whether the top-up callout renders under a staleness
 * banner.
 *
 * AI Insights stacks two banner layers: exactly one staleness banner
 * (``analysisStalenessKind``) and the top-up callout, which is either
 * the actionable +20-cr upgrade or a blocked line naming what full
 * analysis still needs. QA saw the layers repeat each other — "Resume
 * was updated. The current analysis is not relevant." sitting above
 * "Resume changed since the prior run — run a fresh analysis instead of
 * a top-up."
 *
 * Two rules decide it:
 *
 *  - a re-parsed resume or edited competences close the +20-cr scenario
 *    outright — the baseline the top-up would have reused has diverged,
 *    so the callout and its disabled Upgrade button go away entirely;
 *  - an expired window keeps the callout only for the one wording the
 *    staleness banner does not already carry: "upload and transcribe an
 *    interview". The callout's own "top-up window expired" line is the
 *    banner above, restated.
 */
export function showsTopupCallout(
  eligibility: TopupEligibility | null,
  staleness: AnalysisStalenessKind,
): boolean {
  if (!eligibility) return false;
  if (eligibility.eligible) return true;
  if (staleness === "resume" || staleness === "profile") return false;
  return eligibility.reason !== "resume_only_too_old";
}

export interface BulkAnalyzeResponse {
  queued: {
    candidate_vacancy_id: string;
    task_id: string | null;
    run_id: string | null;
    status: string;
  }[];
  failed: {
    candidate_vacancy_id: string;
    error: string;
    status_code: number;
  }[];
}

// Pricing must stay in sync with backend/ee/credits.yaml.
export const AI_ANALYSIS_PRICING = {
  resume_only: 20,
  full: 40,
  topup_to_full: 20,
} as const;

// HRP-667 / HRP-663 — the internal-mobility view of a vacancy.
// `talent_card_id === null` means it was never posted to the talent
// market, so the block offers to post it instead of showing an empty
// shortlist. `has_library_competences` says whether posting is possible
// at all: the matcher scores against library competences, not the AI
// profile's free-text slugs.
export interface VacancyInternalCandidate {
  employee_id: string;
  employee_name: string | null;
  position_title: string | null;
  match_score: number | null;
  status: string;
  /** HRP-711 — set once this employee is in the vacancy's own pipeline;
   *  the row then links to the candidate instead of offering Add. */
  candidate_id: string | null;
  /** HRP-667 REDO — whether the employee is in this viewer's HR read scope.
   *  The name link follows the card rule instead (EmployeeName, HRP-829
   *  REDO). The shortlist is the same for everyone who may read the vacancy
   *  (HRP-703). */
  can_view_profile?: boolean;
}

export interface VacancyInternalCandidates {
  talent_card_id: string | null;
  talent_card_status: string | null;
  has_library_competences: boolean;
  /** HRP-678 — the vacancy's own internal-search switch. */
  internal_search_allowed: boolean;
  items: VacancyInternalCandidate[];
}
