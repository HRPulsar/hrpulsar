// HRP-181 REDO Stage 4 — pure helpers shared between recruitment UI
// pieces. Kept dependency-free so vitest can exercise them without a
// jsdom environment.

import {
  BULK_UPLOAD_ALLOWED_MIME,
  BULK_UPLOAD_MAX_FILES,
  BULK_UPLOAD_MAX_FILE_BYTES,
  BULK_UPLOAD_MAX_TOTAL_BYTES,
  type ManualCandidatePayload,
  type ParsedResumeCertificate,
  type ParsedResumeEducation,
  type ParsedResumeExperience,
  type ParsedResumeLanguage,
  type ParsedResumePayload,
  type StageType,
  type VacancyStage,
  type VacancyStageReplaceItem,
} from "./recruitment-types";

interface PickedFileMeta {
  name: string;
  size: number;
  type: string;
}

/** Translator handed in by the calling component — `useTranslations(
 *  "recruitment")`. Kept structural so vitest can pass a stub that echoes
 *  the key back (HRP-476: tests pin keys, not wording). */
export type RecruitmentTranslate = (
  key: string,
  values?: Record<string, string | number>,
) => string;

const MAX_MB = Math.round(BULK_UPLOAD_MAX_FILE_BYTES / (1024 * 1024));
const MAX_TOTAL_MB = Math.round(BULK_UPLOAD_MAX_TOTAL_BYTES / (1024 * 1024));

export function validateBulkUploadSelection(
  t: RecruitmentTranslate,
  files: ReadonlyArray<PickedFileMeta>,
): string | null {
  if (files.length === 0) return t("bulkUploadPickFile");
  if (files.length > BULK_UPLOAD_MAX_FILES) {
    return t("bulkUploadTooManyFiles", { max: BULK_UPLOAD_MAX_FILES });
  }
  let totalBytes = 0;
  for (const f of files) {
    if (f.size > BULK_UPLOAD_MAX_FILE_BYTES) {
      return t("bulkUploadFileTooLarge", { name: f.name, max: MAX_MB });
    }
    totalBytes += f.size;
    if (f.type) {
      if (!BULK_UPLOAD_ALLOWED_MIME.has(f.type)) {
        return t("bulkUploadUnsupportedType", { name: f.name });
      }
    } else if (!/\.(pdf|docx)$/i.test(f.name)) {
      // Empty MIME means the browser couldn't determine the type — fall
      // back to the extension. The backend re-checks magic bytes anyway.
      return t("bulkUploadUnsupportedType", { name: f.name });
    }
  }
  if (totalBytes > BULK_UPLOAD_MAX_TOTAL_BYTES) {
    return t("bulkUploadBatchTooLarge", { max: MAX_TOTAL_MB });
  }
  return null;
}

interface ManualFormInput {
  full_name: string;
  email: string;
  phone: string;
  linkedin_url: string;
  location: string;
  current_position: string;
  years_of_experience: string;
  source: string;
  notes: string;
}

export function buildManualPayload(
  form: ManualFormInput,
  linkCandidateId?: string | null,
): ManualCandidatePayload {
  const yoe = form.years_of_experience.trim();
  // Not parseInt: a pasted 1.5 is for the API to refuse, not to save as 1.
  const yoeNum = yoe ? Number(yoe) : null;
  return {
    full_name: form.full_name.trim(),
    email: form.email.trim() || null,
    phone: form.phone.trim() || null,
    linkedin_url: form.linkedin_url.trim() || null,
    location: form.location.trim() || null,
    current_position: form.current_position.trim() || null,
    years_of_experience:
      yoeNum !== null && Number.isFinite(yoeNum) ? yoeNum : null,
    source: form.source.trim() || null,
    notes: form.notes.trim() || null,
    link_candidate_id: linkCandidateId ?? null,
  };
}

export function manualPayloadValidationError(
  t: RecruitmentTranslate,
  form: ManualFormInput,
): string | null {
  if (!form.full_name.trim()) return t("candidateFullNameRequired");
  if (!form.email.trim() && !form.phone.trim()) {
    return t("candidateContactRequired");
  }
  return null;
}

// ---------------------------------------------------------------------------
// Stages drawer helpers
// ---------------------------------------------------------------------------

export interface StageDraftRow {
  key: string;
  id: string | null;
  name: string;
  code: string;
  color: string;
  stage_type: StageType;
}

export function stageFromServer(stage: VacancyStage): StageDraftRow {
  return {
    key: stage.id,
    id: stage.id,
    name: stage.name,
    code: stage.code,
    color: stage.color ?? "",
    stage_type: stage.stage_type,
  };
}

export function stageFromDefault(
  stage: VacancyStage,
  genKey: () => string,
): StageDraftRow {
  return {
    key: genKey(),
    id: null,
    name: stage.name,
    code: stage.code,
    color: stage.color ?? "",
    stage_type: stage.stage_type,
  };
}

export function buildStagesPayload(
  draft: ReadonlyArray<StageDraftRow>,
): VacancyStageReplaceItem[] {
  return draft.map((s, idx) => ({
    id: s.id,
    name: s.name.trim(),
    code: s.code.trim(),
    sort_order: idx,
    stage_type: s.stage_type,
    color: s.color.trim() || null,
  }));
}

export function stagesValidationError(
  t: RecruitmentTranslate,
  draft: ReadonlyArray<StageDraftRow>,
): string | null {
  if (draft.length === 0) return t("stagesAtLeastOne");
  for (const s of draft) {
    if (!s.name.trim() || !s.code.trim()) {
      return t("stageNameCodeRequired");
    }
  }
  return null;
}

// ---------------------------------------------------------------------------
// Parsed-resume section editors (HRP-181 REDO Stage 5)
//
// The candidate card lets a recruiter touch up parsed sections without
// re-running the LLM. The backend PATCH endpoint takes the whole
// ``parsed_resume_jsonb`` payload, so each Save replaces one section
// inside a copy of the current payload and ships the result back.
// ---------------------------------------------------------------------------

export type ParsedResumeSectionKey =
  | "summary"
  | "skills"
  | "experience"
  | "education"
  | "languages"
  | "certificates";

type SectionValue<K extends ParsedResumeSectionKey> = K extends "summary"
  ? string | null
  : K extends "skills"
    ? string[]
    : K extends "experience"
      ? ParsedResumeExperience[]
      : K extends "education"
        ? ParsedResumeEducation[]
        : K extends "languages"
          ? ParsedResumeLanguage[]
          : K extends "certificates"
            ? ParsedResumeCertificate[]
            : never;

/** Trim a string field and collapse empty values to ``null`` for the PATCH. */
function cleanStringField(value: string | null | undefined): string | null {
  if (typeof value !== "string") return null;
  const trimmed = value.trim();
  return trimmed ? trimmed : null;
}

/** Drop empty trailing items so the saved payload never carries blanks.
 *
 * Stage 5: the LLM parser emits ``position`` (canonical) plus ``role``
 * (back-compat) per experience entry. The recruiter-facing editor mirrors
 * the same value to ``title`` for now so any consumer still reading the
 * legacy alias keeps working. Emit all three keys on save.
 */
function pruneExperience(items: ParsedResumeExperience[]): ParsedResumeExperience[] {
  return items
    .map((e) => {
      const position = cleanStringField(e.position ?? e.title ?? e.role);
      return {
        position,
        role: position,
        title: position,
        company: cleanStringField(e.company),
        start_date: cleanStringField(e.start_date),
        end_date: cleanStringField(e.end_date),
        description: cleanStringField(e.description),
      };
    })
    .filter(
      (e) =>
        e.position ||
        e.company ||
        e.start_date ||
        e.end_date ||
        e.description,
    );
}

function pruneEducation(items: ParsedResumeEducation[]): ParsedResumeEducation[] {
  return items
    .map((e) => ({
      institution: cleanStringField(e.institution),
      degree: cleanStringField(e.degree),
      field: cleanStringField(e.field),
      start_date: cleanStringField(e.start_date),
      end_date: cleanStringField(e.end_date),
    }))
    .filter(
      (e) =>
        e.institution ||
        e.degree ||
        e.field ||
        e.start_date ||
        e.end_date,
    );
}

function pruneLanguages(items: ParsedResumeLanguage[]): ParsedResumeLanguage[] {
  return items
    .map((l) => ({
      name: cleanStringField(l.name),
      level: cleanStringField(l.level),
    }))
    .filter((l) => l.name || l.level);
}

function pruneCertificates(
  items: ParsedResumeCertificate[],
): ParsedResumeCertificate[] {
  return items
    .map((c) => ({
      name: cleanStringField(c.name),
      issuer: cleanStringField(c.issuer),
      issued_at: cleanStringField(c.issued_at),
    }))
    .filter((c) => c.name || c.issuer || c.issued_at);
}

function pruneSkills(items: string[]): string[] {
  const cleaned = items
    .map((s) => (typeof s === "string" ? s.trim() : ""))
    .filter((s) => s.length > 0);
  // Dedupe while preserving order — recruiters can paste a chip list and
  // we should not turn a single typo into two near-duplicate entries.
  return Array.from(new Set(cleaned));
}

/**
 * Produce a new ``parsed_resume_jsonb`` payload with one section
 * replaced by the supplied value. The previous payload is treated as
 * read-only; the function returns a shallow copy so the caller can drop
 * the result straight into ``PATCH /candidates/{id}`` without worrying
 * about state aliasing.
 */
export function updateParsedResumeSection<K extends ParsedResumeSectionKey>(
  payload: ParsedResumePayload | null | undefined,
  section: K,
  value: SectionValue<K>,
): ParsedResumePayload {
  const base: ParsedResumePayload = payload ? { ...payload } : {};
  switch (section) {
    case "summary":
      base.summary = cleanStringField(value as string | null);
      break;
    case "skills":
      base.skills = pruneSkills(value as string[]);
      break;
    case "experience":
      base.experience = pruneExperience(value as ParsedResumeExperience[]);
      break;
    case "education":
      base.education = pruneEducation(value as ParsedResumeEducation[]);
      break;
    case "languages":
      base.languages = pruneLanguages(value as ParsedResumeLanguage[]);
      break;
    case "certificates":
      base.certificates = pruneCertificates(value as ParsedResumeCertificate[]);
      break;
  }
  return base;
}

export const emptyExperience: () => ParsedResumeExperience = () => ({
  position: "",
  role: "",
  title: "",
  company: "",
  start_date: "",
  end_date: "",
  description: "",
});

export const emptyEducation: () => ParsedResumeEducation = () => ({
  institution: "",
  degree: "",
  field: "",
  start_date: "",
  end_date: "",
});

export const emptyLanguage: () => ParsedResumeLanguage = () => ({
  name: "",
  level: "",
});

export const emptyCertificate: () => ParsedResumeCertificate = () => ({
  name: "",
  issuer: "",
  issued_at: "",
});

// ── HRP-386 / HRP-418: interview ↔ Manager-assessment round labels ──────

/** Minimal shape of a Manager-assessment round the Interviews block reads. */
export interface RoundLabelSource {
  type: string;
  round_number?: number | null;
}

/** "Pre-interview" / "Interview 2" / "Final" — same wording as the
 *  Manager assessments round tabs, so the two blocks agree on what a
 *  round is called. */
export function labelForAssessmentRound(
  t: RecruitmentTranslate,
  round: RoundLabelSource,
): string {
  if (round.type === "pre_interview") {
    return t("managerAssessmentRoundPreInterview");
  }
  if (round.type === "final") return t("managerAssessmentRoundFinal");
  return t("managerAssessmentRoundInterview", {
    number: round.round_number ?? "?",
  });
}

/** Splits an ISO timestamp into the `<input type="date">` /
 *  `<input type="time">` pair the Schedule modal binds to. Local time —
 *  the recruiter picks a wall-clock slot, not a UTC instant. */
export function splitLocalDateTime(iso: string | null | undefined): {
  date: string;
  time: string;
} {
  if (!iso) return { date: "", time: "" };
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return { date: "", time: "" };
  const pad = (n: number) => String(n).padStart(2, "0");
  return {
    date: `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`,
    time: `${pad(d.getHours())}:${pad(d.getMinutes())}`,
  };
}

/** Inverse of {@link splitLocalDateTime}. Returns null when no date was
 *  picked; a missing time defaults to midnight local. */
export function joinLocalDateTime(
  date: string,
  time: string,
): string | null {
  if (!date) return null;
  const parsed = new Date(`${date}T${time || "00:00"}`);
  return Number.isNaN(parsed.getTime()) ? null : parsed.toISOString();
}

/**
 * HRP-680 — DOM id of the Interviews block on the candidate page.
 *
 * Shared so the "Go to interviews" shortcut in the AI Insights banner
 * and the section itself cannot drift apart. An id rather than the
 * section's ``data-testid``: this is product behaviour, and it doubles
 * as a real ``#`` anchor target.
 */
export const CANDIDATE_INTERVIEWS_ANCHOR_ID = "candidate-interviews";

/** HRP-992: the code a pre-check gate stopped an analysis with (stored on
 * the run and the interview) → key in the `recruitment` catalog, so the
 * reason reads in the viewer's language. Any other failure text is shown
 * as stored. */
const PRECHECK_REASON_KEYS: Record<string, string> = {
  analysis_precheck_not_resume: "aiPrecheckNotResume",
  analysis_precheck_transcript_unusable: "aiPrecheckTranscriptUnusable",
  analysis_precheck_wrong_language: "aiPrecheckWrongLanguage",
};

export function analysisFailureText(
  t: (key: string) => string,
  error: string | null | undefined,
): string | undefined {
  if (!error) return undefined;
  const key = PRECHECK_REASON_KEYS[error];
  return key ? t(key) : error;
}

// HRP-1331: one formatter for every recruitment score on screen - "2.5" in
// en, "2,5" in ru - with the fixed decimals the scores always had. Exports
// (.csv/.xlsx) keep their plain numbers. Cached per locale and precision:
// a table formats several scores per row.
const scoreFormats = new Map<string, Intl.NumberFormat>();

function scoreFormat(
  locale: string,
  kind: string,
  options: Intl.NumberFormatOptions,
): Intl.NumberFormat {
  const key = `${locale}:${kind}`;
  let fmt = scoreFormats.get(key);
  if (!fmt) {
    fmt = new Intl.NumberFormat(locale, options);
    scoreFormats.set(key, fmt);
  }
  return fmt;
}

export function formatScore(
  value: number | null | undefined,
  locale: string,
  digits = 1,
): string {
  if (value === null || value === undefined) return "—";
  return scoreFormat(locale, String(digits), {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  }).format(value);
}

/** A score to edit: the reader's decimal separator, every decimal the value
 * has (a rounded draft would change the score on a bare Enter), no grouping. */
export function formatScoreDraft(value: number, locale: string): string {
  return scoreFormat(locale, "draft", {
    maximumFractionDigits: 20,
    useGrouping: false,
  }).format(value);
}
