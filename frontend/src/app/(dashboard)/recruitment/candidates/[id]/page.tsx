"use client";

import {
  type ComponentProps,
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import Link from "next/link";
import { useParams, useRouter, useSearchParams } from "next/navigation";
import { useTranslations } from "next-intl";
import {
  Download,
  FileText,
  Link2,
  Mail,
  MapPin,
  Phone,
  ShieldCheck,
} from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Card,
  CardContent,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import { Label } from "@/components/ui/label";
import { toast } from "sonner";
import { ApiError, api } from "@/lib/api";
import { usePermissions } from "@/hooks/use-permissions";
import { cn } from "@/lib/utils";
import { BADGE_OUTLINE } from "@/lib/badge-tones";
import { AiInsightsSection } from "@/components/recruitment/ai-insights-section";
import { CandidateDecisionRail } from "@/components/recruitment/candidate-decision-rail";
import { RecruitmentSearch } from "@/components/recruitment/recruitment-search";
import { RoleCoverageCard } from "@/components/recruitment/role-coverage-card";
import { CandidateInterviewsSection } from "@/components/recruitment/candidate-interviews-section";
import { InterviewQuestionSets } from "@/components/recruitment/interview-question-sets";
import { ManagerAssessmentSection } from "@/components/recruitment/manager-assessment-section";
import { ParsedResumeEditor } from "@/components/recruitment/parsed-resume-editor";
import { VacancyApplicationsCard } from "@/components/recruitment/vacancy-applications-card";
import { useAuth } from "@/context/auth-context";
import { vacancyLocks } from "@/lib/vacancy-status";
import {
  fileTypeLabel,
  parseStatusLabel,
  type CandidateCanonical,
  type CandidateCanonicalCard,
  type ResumeExcerpt,
} from "@/lib/recruitment-types";

// HRP-476: labels live in the `recruitment` i18n namespace; this list only
// owns the payload key → input type → key relation.
const PERSONAL_FIELDS: Array<{
  key: keyof PersonalEditState;
  labelKey: string;
  type?: "email" | "url" | "text" | "number" | "textarea";
}> = [
  { key: "full_name", labelKey: "candidateFieldFullName" },
  { key: "email", labelKey: "columnEmail", type: "email" },
  { key: "phone", labelKey: "candidateFieldPhone" },
  { key: "linkedin_url", labelKey: "candidateFieldLinkedinUrl", type: "url" },
  { key: "location", labelKey: "candidateFieldLocation" },
  { key: "current_position", labelKey: "candidateFieldCurrentPosition" },
  {
    key: "years_of_experience",
    labelKey: "candidateFieldYearsExperience",
    type: "number",
  },
  { key: "source", labelKey: "columnSource" },
  { key: "notes", labelKey: "candidateFieldNotes", type: "textarea" },
];

// HRP-1381: whole years, 0 to 80, as the API accepts. A number input takes a
// sign, an exponent and a separator from the keyboard whatever its min and
// step; browser shortcuts (Ctrl and "-") pass.
const YEARS_INPUT_PROPS: ComponentProps<typeof Input> = {
  min: 0,
  max: 80,
  step: 1,
  inputMode: "numeric",
  onKeyDown: (e) => {
    if (e.ctrlKey || e.metaKey || e.altKey) return;
    if (["-", "+", "e", "E", ".", ","].includes(e.key)) e.preventDefault();
  },
};

interface PersonalEditState {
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

function toEditState(c: CandidateCanonical): PersonalEditState {
  return {
    full_name: c.full_name ?? "",
    email: c.email ?? "",
    phone: c.phone ?? "",
    linkedin_url: c.linkedin_url ?? "",
    location: c.location ?? "",
    current_position: c.current_position ?? "",
    years_of_experience:
      c.years_of_experience !== null && c.years_of_experience !== undefined
        ? String(c.years_of_experience)
        : "",
    source: c.source ?? "",
    notes: c.notes ?? "",
  };
}

export default function CandidateDetailPage() {
  const { id } = useParams<{ id: string }>();
  const t = useTranslations("recruitment");
  const tc = useTranslations("common");
  const searchParams = useSearchParams();
  const router = useRouter();
  // HRP-181 REDO: candidate cards are reached from a vacancy funnel.
  // ``vacancyId`` query param keeps the breadcrumb anchored to that
  // vacancy so Back lands on the vacancy detail. HRP-840: without it the
  // card was opened from the Candidates list (or search), so Back goes
  // there — never to the vacancies list, which is not where the user was.
  const vacancyContextId = searchParams.get("vacancyId");
  // HRP-460: the "Interview questions ready" email links straight to
  // the generated set.
  const questionSetContextId = searchParams.get("questionSet");
  const backHref = vacancyContextId
    ? `/recruitment/requisitions/${vacancyContextId}`
    : "/recruitment/candidates";
  const [card, setCard] = useState<CandidateCanonicalCard | null>(null);
  // HRP-418 REDO: bumped when Manager assessments creates a round, so the
  // Interviews block re-reads the round list it renders names from.
  const [roundsVersion, setRoundsVersion] = useState(0);
  const [etag, setEtag] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const { user } = useAuth();
  // HRP-205: tenant flag that lets hiring managers see Interview questions
  // above the parsed resume — they open the card minutes before the call
  // and the questions are what they came for.
  const [questionsAboveResume, setQuestionsAboveResume] = useState(false);
  // HRP-680: AI Insights owns the analysis, the parsed-resume card owns
  // the text it quoted. The page is the only thing that sees both, so it
  // carries the citations across — the two cards stay independent.
  const [resumeExcerpts, setResumeExcerpts] = useState<ResumeExcerpt[]>([]);
  // HRP-1322: the decision rail and the role-profile card read the queue's
  // own row and the matrix; a block that moved a score, the resume or the
  // analysis bumps this so both re-read without a reload of the page -
  // when something changed, never on a poll that changed nothing.
  const [decisionVersion, setDecisionVersion] = useState(0);
  const bumpDecision = useCallback(() => setDecisionVersion((v) => v + 1), []);
  // Stable: AI Insights calls it from an effect that runs on each of its
  // polls; the same citations keep the same state.
  const onExcerptsChange = useCallback((excerpts: ResumeExcerpt[]) => {
    setResumeExcerpts((prev) =>
      JSON.stringify(prev) === JSON.stringify(excerpts) ? prev : excerpts,
    );
  }, []);

  // The application the rail is about: the vacancy the page was opened
  // from, else the latest one (the card lists them newest first).
  const decisionApplication = useMemo(() => {
    const applications = card?.vacancy_applications ?? [];
    return (
      applications.find((a) => a.vacancy_id === vacancyContextId) ??
      applications[0] ??
      null
    );
  }, [card?.vacancy_applications, vacancyContextId]);

  const assessmentVacancies = useMemo(
    () =>
      (card?.vacancy_applications ?? []).map((a) => ({
        id: a.cv_id,
        vacancy_id: a.vacancy_id,
        vacancy_title: a.vacancy_title,
        // HRP-836: the vacancy's status freezes its rounds.
        read_only: vacancyLocks(a.vacancy_status, "manager_assessments"),
      })),
    [card?.vacancy_applications],
  );

  // HRP-704: one definition of "this candidate has a resume" for the
  // whole page, matching the backend predicate — the canonical
  // parsed-resume mirror (manual entry, bulk import) OR a completed file
  // of type `resume`. The Generate-questions gate used to read the mirror
  // alone and the Analyze gate the union, so the same candidate could be
  // offered one and refused the other.
  const hasResume = useMemo(
    () =>
      card?.parsed_resume_jsonb != null ||
      (card?.candidate_files ?? []).some(
        (f) => f.file_type === "resume" && f.parse_status === "completed",
      ),
    [card?.parsed_resume_jsonb, card?.candidate_files],
  );

  // HRP-205 / HRP-202: per-vacancy options shared by the Interview
  // questions and Interviews sections. `has_parsed_resume` gates the
  // Generate button — question generation requires a parsed resume.
  const interviewVacancyOptions = useMemo(
    () =>
      (card?.vacancy_applications ?? []).map((a) => ({
        id: a.vacancy_id,
        title:
          a.vacancy_title ??
          t("candidateVacancyFallback", { id: a.vacancy_id.slice(0, 8) }),
        candidate_vacancy_id: a.cv_id,
        has_parsed_resume: hasResume,
        // HRP-836: what the vacancy's status freezes, per block.
        questions_read_only: vacancyLocks(a.vacancy_status, "questions"),
        interviews_read_only: vacancyLocks(a.vacancy_status, "interviews"),
      })),
    [card?.vacancy_applications, hasResume, t],
  );

  // Mirrors backend resolve_user_role: whoever sees all of hiring or runs
  // it (`RecruitmentScope.full_payload`, HRP-830) reads the full payload
  // before the hiring_manager slice (see recruitment/common.py).
  const { canManageSection, seesAllHiring } = usePermissions();
  const isHiringManager =
    (user?.roles ?? []).includes("hiring_manager") &&
    !(seesAllHiring || canManageSection("recruitment"));

  useEffect(() => {
    // Only hiring managers can be affected by the flag — skip the round
    // trip for everyone else.
    if (!isHiringManager) return;
    let cancelled = false;
    api
      .get<{ hm_questions_above_resume: boolean }>("/recruitment/settings/ui")
      .then((s) => {
        if (!cancelled) setQuestionsAboveResume(s.hm_questions_above_resume);
      })
      .catch(() => {
        /* default order when the flag is unreadable */
      });
    return () => {
      cancelled = true;
    };
  }, [isHiringManager]);

  // A re-read (after a score write) and a local save can cross: only the
  // newest lands, or an older card and its ETag overwrite the saved ones
  // and the next save answers 412. A save bumps the counter too.
  const loadSeq = useRef(0);
  const load = useCallback(async () => {
    const seq = ++loadSeq.current;
    try {
      setLoading(true);
      const { data, headers } = await api.getWithMeta<CandidateCanonicalCard>(
        `/recruitment/candidates/${id}/card`,
      );
      if (seq !== loadSeq.current) return;
      setCard(data);
      setEtag(headers.get("ETag"));
    } catch (err) {
      if (seq !== loadSeq.current) return;
      setError(err instanceof Error ? err.message : t("candidateLoadFailed"));
    } finally {
      setLoading(false);
    }
  }, [id, t]);

  useEffect(() => {
    load();
  }, [load]);

  // HRP-494 REDO: the analysis emails deep-link to ``#ai-insights``, but
  // the card is fetched after mount — the browser resolves the fragment
  // against the loading placeholder, finds nothing and stays at the top.
  // Repeat the jump once the data that renders the target has landed.
  // Once per visit: ``card`` is replaced after every save, and a page
  // that yanks itself back to the anchor on each of those is worse than
  // one that never scrolled.
  const deepLinkHandled = useRef(false);
  useEffect(() => {
    if (!card || deepLinkHandled.current) return;
    const anchorId = window.location.hash.slice(1);
    if (!anchorId) return;
    // HRP-442 REDO: Interview questions scrolls itself, once its own
    // request has landed — its height here is a loading placeholder, so
    // jumping now leaves the reader above the finished block.
    if (anchorId === "interview-questions") return;
    // HRP-379 REDO: same for Manager assessments — it scrolls itself once
    // the round the email named is selected.
    if (anchorId === "manager-assessments") return;
    deepLinkHandled.current = true;
    document.getElementById(anchorId)?.scrollIntoView({
      block: "start",
      behavior: window.matchMedia?.("(prefers-reduced-motion: reduce)").matches
        ? "auto"
        : "smooth",
    });
  }, [card]);

  if (loading && !card) {
    return (
      <div className="py-12 text-center text-muted-foreground">
        {tc("loading")}
      </div>
    );
  }

  if (!card) {
    return (
      <div className="space-y-3 py-12 text-center text-muted-foreground">
        <p>{error || t("candidateNotFound")}</p>
        <Button
          variant="outline"
          size="sm"
          onClick={() => router.push(backHref)}
        >
          {t("actionBack")}
        </Button>
      </div>
    );
  }

  return (
    <div
      data-testid="recruitment-candidate-detail"
      className="space-y-6"
    >
      <Header card={card} backHref={backHref} />
      <RecruitmentSearch />
      {/* HRP-1322: the resume reads on the left, the decision sits on the
          right. The rail is first in the DOM so a narrow screen opens on
          the status and the actions, not at the end of the resume.
          reading-flow (Chromium 137+) moves Tab along the grid as it is
          drawn - the resume, then the rail on a wide screen, where
          lg:order puts the rail second; with no order set below lg it is
          the DOM order. Other browsers ignore it and keep the DOM order. */}
      <div className="grid gap-6 lg:grid-cols-3 [reading-flow:grid-order]">
        <aside className="space-y-4 lg:order-2 lg:col-span-1">
          <CandidateDecisionRail
            candidateId={card.id}
            application={decisionApplication}
            reloadToken={decisionVersion}
            onChanged={() => void load()}
          />
          <PersonalCard
            card={card}
            etag={etag}
            onSaved={(c, newEtag) => {
              loadSeq.current += 1;
              setCard((prev) =>
                prev
                  ? {
                      ...prev,
                      ...c,
                    }
                  : prev,
              );
              setEtag(newEtag);
            }}
          />
          <FilesCard files={card.candidate_files} />
        </aside>
        <div className="space-y-4 lg:order-1 lg:col-span-2">
          {(() => {
            const questionsSection = (
              <InterviewQuestionSets
                key="question-sets"
                candidateId={card.id}
                vacancyOptions={interviewVacancyOptions}
                initialVacancyId={vacancyContextId ?? undefined}
                initialQuestionSetId={questionSetContextId ?? undefined}
              />
            );
            const resumeSection = (
              <ParsedResumeEditor
                key="resume"
                card={card}
                etag={etag}
                excerpts={resumeExcerpts}
                onSaved={(c, newEtag) => {
                  loadSeq.current += 1;
                  setCard((prev) =>
                    prev
                      ? {
                          ...prev,
                          ...c,
                        }
                      : prev,
                  );
                  setEtag(newEtag);
                  // A resume typed in by hand is a resume: the queue status
                  // may have left "needs evidence".
                  bumpDecision();
                }}
              />
            );
            // HRP-1322: what the materials show against the vacancy profile.
            const coverageSection = decisionApplication && (
              <RoleCoverageCard
                key="role-coverage"
                vacancyId={decisionApplication.vacancy_id}
                cvId={decisionApplication.cv_id}
                reloadToken={decisionVersion}
                canRunAnalysis={canManageSection("recruitment")}
              />
            );
            // HRP-830: the analysis runs and their history are `manage` on
            // recruitment end to end - a `view` holder gets no block
            // rather than an error toast on every open.
            const insightsSection = canManageSection("recruitment") && (
              <AiInsightsSection
                key="ai-insights"
                candidateId={card.id}
                vacancyApplications={card.vacancy_applications}
                initialVacancyId={vacancyContextId ?? undefined}
                onExcerptsChange={onExcerptsChange}
                onAnalysisSettled={bumpDecision}
                // HRP-488: a manually added candidate has nothing to
                // analyse. Either a parsed resume file or the canonical
                // parsed-resume mirror (manual entry, bulk import) is
                // enough to unblock Analyze — HRP-704 made that one
                // shared `hasResume` for the page.
                hasParsedResume={hasResume}
              />
            );
            const applicationsSection = (
              <VacancyApplicationsCard
                key="vacancy-applications"
                card={card}
              />
            );
            // HRP-424: the blocks follow the sourcing timeline — resume in,
            // application created, AI verdict, interview questions.
            // HRP-205: when the tenant flag is on, hiring managers get the
            // questions first — the "20 minutes before the interview" path.
            return questionsAboveResume && isHiringManager
              ? [
                  questionsSection,
                  resumeSection,
                  coverageSection,
                  applicationsSection,
                  insightsSection,
                ]
              : [
                  resumeSection,
                  coverageSection,
                  applicationsSection,
                  insightsSection,
                  questionsSection,
                ];
          })()}
          <CandidateInterviewsSection
            candidateId={card.id}
            vacancyOptions={interviewVacancyOptions}
            initialVacancyId={vacancyContextId ?? undefined}
            candidateEmail={card.email}
            roundsVersion={roundsVersion}
            // An interview's analysis can move the AI score.
            onProcessingDone={bumpDecision}
          />
          <ManagerAssessmentSection
            vacancies={assessmentVacancies}
            initialVacancyId={vacancyContextId ?? undefined}
            onRoundsChanged={() => setRoundsVersion((v) => v + 1)}
            // HRP-812: the Mgr value in Vacancy applications comes from the
            // card, so re-read it after any write that can move the score.
            // ``card`` stays mounted meanwhile — only the first load gates
            // the page on ``loading``.
            onScoresChanged={() => {
              void load();
              bumpDecision();
            }}
          />
        </div>
      </div>
    </div>
  );
}

function Header({
  card,
  backHref,
}: {
  card: CandidateCanonicalCard;
  backHref: string;
}) {
  const t = useTranslations("recruitment");
  const isArchived = !!card.archived_at;
  // HRP-989: GDPR export / erasure is the admin and hr roles' (backend
  // `require_role("admin", "hr")`).
  const { isAdmin, isHr } = usePermissions();
  return (
    <div className="flex flex-wrap items-start justify-between gap-3">
      <div>
        <h1
          className="text-2xl font-semibold tracking-tight"
          data-testid="candidate-card-full-name"
        >
          {card.full_name}
        </h1>
        <p className="mt-1 flex flex-wrap items-center gap-3 text-sm text-muted-foreground">
          {card.email && (
            <span className="inline-flex items-center gap-1">
              <Mail className="size-3.5" /> {card.email}
            </span>
          )}
          {card.phone && (
            <span className="inline-flex items-center gap-1">
              <Phone className="size-3.5" /> {card.phone}
            </span>
          )}
          {card.linkedin_url && (
            <a
              href={card.linkedin_url}
              target="_blank"
              rel="noreferrer"
              className="inline-flex items-center gap-1 hover:underline"
            >
              <Link2 className="size-3.5" /> LinkedIn
            </a>
          )}
          {card.location && (
            <span className="inline-flex items-center gap-1">
              <MapPin className="size-3.5" /> {card.location}
            </span>
          )}
          {/* HRP-663: the card is where the hire/no-hire call happens —
              it has to say the person already works here. */}
          {card.is_employee && (
            <Badge
              variant="outline"
              className={cn("border", BADGE_OUTLINE.indigo)}
              data-testid="candidate-card-internal-badge"
            >
              {t("internalCandidateBadge")}
            </Badge>
          )}
          {isArchived && (
            <Badge variant="outline" className="border-rose-200 text-rose-700">
              {t("statusArchived")}
            </Badge>
          )}
        </p>
      </div>
      <div className="flex flex-wrap items-center gap-2">
        {(isAdmin || isHr) && (
          <Button
            variant="outline"
            render={<Link href={`/recruitment/candidates/${card.id}/gdpr`} />}
            data-testid="candidate-card-gdpr-link"
          >
            <ShieldCheck className="size-4" />
            {t("candidateGdprAction")}
          </Button>
        )}
        <Button
          variant="outline"
          render={<Link href={backHref} />}
          data-testid="candidate-card-back"
        >
          {t("actionBack")}
        </Button>
      </div>
    </div>
  );
}

interface PersonalCardProps {
  card: CandidateCanonicalCard;
  etag: string | null;
  onSaved: (updated: CandidateCanonical, etag: string | null) => void;
}

function PersonalCard({ card, etag, onSaved }: PersonalCardProps) {
  const t = useTranslations("recruitment");
  const tc = useTranslations("common");
  // HRP-830: editing the candidate is `manage` on recruitment.
  const canEdit = usePermissions().canManageSection("recruitment");
  const [editing, setEditing] = useState(false);
  const [form, setForm] = useState<PersonalEditState>(() => toEditState(card));
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    if (!editing) setForm(toEditState(card));
  }, [card, editing]);

  const save = useCallback(async () => {
    const trimmedFullName = form.full_name.trim();
    if (!trimmedFullName) {
      // Backend Candidate.full_name is NOT NULL — block here so the user
      // gets a clear inline error instead of a 500 IntegrityError.
      toast.error(t("candidateFullNameRequired"));
      return;
    }
    setBusy(true);
    try {
      // Not parseInt: a pasted 1.5 is for the API to refuse, not to save as 1.
      const yoeNum = form.years_of_experience.trim()
        ? Number(form.years_of_experience)
        : null;
      const payload = {
        full_name: trimmedFullName,
        email: form.email.trim() || null,
        phone: form.phone.trim() || null,
        linkedin_url: form.linkedin_url.trim() || null,
        location: form.location.trim() || null,
        current_position: form.current_position.trim() || null,
        years_of_experience:
          yoeNum !== null && Number.isFinite(yoeNum) ? yoeNum : null,
        source: form.source.trim() || null,
        notes: form.notes.trim() || null,
      };
      const { data, headers } = await api.sendWithMeta<CandidateCanonical>(
        `/recruitment/candidates/${card.id}`,
        "PATCH",
        payload,
        etag ? { headers: { "If-Match": etag } } : undefined,
      );
      onSaved(data, headers.get("ETag"));
      setEditing(false);
      toast.success(t("candidateToastUpdated"));
    } catch (err) {
      if (err instanceof ApiError && err.status === 412) {
        toast.error(t("candidateConflictReload"));
      } else {
        toast.error(
          err instanceof Error ? err.message : t("candidateSaveFailed"),
        );
      }
    } finally {
      setBusy(false);
    }
  }, [card.id, etag, form, onSaved, t]);

  return (
    <Card data-testid="candidate-card-section-personal">
      <CardHeader className="flex flex-row items-center justify-between gap-2">
        <CardTitle className="text-sm">{t("candidatePersonalInfo")}</CardTitle>
        {!editing ? (
          canEdit && (
            <Button
              variant="ghost"
              size="sm"
              onClick={() => setEditing(true)}
              data-testid="candidate-card-edit-personal-btn"
            >
              {t("actionEdit")}
            </Button>
          )
        ) : (
          <div className="flex gap-1">
            <Button
              variant="ghost"
              size="sm"
              onClick={() => setEditing(false)}
              disabled={busy}
            >
              {tc("cancel")}
            </Button>
            <Button
              size="sm"
              onClick={save}
              disabled={busy}
              data-testid="candidate-card-save-personal-btn"
            >
              {busy ? t("actionSaving") : t("save")}
            </Button>
          </div>
        )}
      </CardHeader>
      <CardContent className="space-y-3 text-sm">
        {editing ? (
          PERSONAL_FIELDS.map(({ key, labelKey, type }) => (
            <div key={key} className="space-y-1">
              <Label className="text-xs" htmlFor={`personal-${key}`}>
                {t(labelKey)}
              </Label>
              {type === "textarea" ? (
                <Textarea
                  id={`personal-${key}`}
                  rows={3}
                  value={form[key]}
                  onChange={(e) =>
                    setForm((p) => ({ ...p, [key]: e.target.value }))
                  }
                />
              ) : (
                <Input
                  id={`personal-${key}`}
                  type={type ?? "text"}
                  {...(type === "number" && YEARS_INPUT_PROPS)}
                  value={form[key]}
                  onChange={(e) =>
                    setForm((p) => ({ ...p, [key]: e.target.value }))
                  }
                />
              )}
            </div>
          ))
        ) : (
          <dl className="grid grid-cols-1 gap-2">
            <ReadField label={t("columnEmail")} value={card.email} />
            <ReadField label={t("candidateFieldPhone")} value={card.phone} />
            <ReadField
              label={t("candidateFieldLinkedin")}
              value={card.linkedin_url}
            />
            <ReadField
              label={t("candidateFieldLocation")}
              value={card.location}
            />
            <ReadField
              label={t("candidateFieldCurrentPosition")}
              value={card.current_position}
            />
            <ReadField
              label={t("candidateFieldYearsExperience")}
              value={
                card.years_of_experience !== null
                  ? `${card.years_of_experience}`
                  : null
              }
            />
            <ReadField label={t("columnSource")} value={card.source} />
            <ReadField label={t("candidateFieldNotes")} value={card.notes} />
          </dl>
        )}
      </CardContent>
    </Card>
  );
}

function ReadField({
  label,
  value,
}: {
  label: string;
  value: string | null | undefined;
}) {
  return (
    <div className="flex flex-col">
      <dt className="text-xs uppercase tracking-wide text-muted-foreground">
        {label}
      </dt>
      <dd className="text-sm text-foreground">
        {value && value.trim() ? value : "—"}
      </dd>
    </div>
  );
}

function FilesCard({
  files,
}: {
  files: CandidateCanonicalCard["candidate_files"];
}) {
  const t = useTranslations("recruitment");
  if (files.length === 0) {
    return (
      <Card data-testid="candidate-card-section-files">
        <CardHeader>
          <CardTitle className="text-sm">{t("candidateFilesTitle")}</CardTitle>
        </CardHeader>
        <CardContent>
          <p className="text-xs text-muted-foreground">
            {t("candidateNoFiles")}
          </p>
        </CardContent>
      </Card>
    );
  }
  return (
    <Card data-testid="candidate-card-section-files">
      <CardHeader>
        <CardTitle className="text-sm">{t("candidateFilesTitle")}</CardTitle>
      </CardHeader>
      <CardContent className="space-y-2 text-sm">
        {files.map((f) => (
          <div
            key={f.id}
            className="flex items-center justify-between rounded-md border px-3 py-2"
            data-testid={`candidate-card-file-${f.id}`}
          >
            <div className="flex min-w-0 items-center gap-2">
              <FileText className="size-4 text-muted-foreground" />
              <div className="min-w-0">
                <p className="truncate text-sm">{f.original_filename}</p>
                <p className="text-xs text-muted-foreground">
                  {fileTypeLabel(t, f.file_type)} · {parseStatusLabel(t, f.parse_status)}
                </p>
              </div>
            </div>
            {f.file_type === "resume" && (
              <Button
                variant="ghost"
                size="icon-sm"
                onClick={() => downloadResume(f.id, t("candidateDownloadFailed"))}
                aria-label={t("candidateDownloadResume")}
                data-testid={`candidate-card-file-${f.id}-download`}
              >
                <Download className="size-4" />
              </Button>
            )}
          </div>
        ))}
      </CardContent>
    </Card>
  );
}

// HRP-476: the fallback message is passed in — the helper sits outside the
// component tree and cannot call `useTranslations` itself.
async function downloadResume(fileId: string, failedMessage: string) {
  try {
    // HRP-347: the endpoint returns a presigned URL envelope, not the file
    // bytes; ``disposition=attachment`` makes the URL force a download with
    // the original filename.
    const res = await api.get<{ url: string }>(
      `/recruitment/resumes/${fileId}/download?disposition=attachment`,
    );
    const a = document.createElement("a");
    a.href = res.url;
    a.rel = "noopener";
    a.click();
  } catch (err) {
    toast.error(err instanceof Error ? err.message : failedMessage);
  }
}
