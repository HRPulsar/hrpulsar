"use client";

// HRP-756: one work container - a process or a project. HRP-1280: the
// answer first (people's time before and after AI, and what is left To
// finish), then the steps as a Map (default) or a Table with one step panel,
// and the Steps tab to edit them. The To do tab and the "What's next" popup
// are folded into To finish; an old `?tab=gaps` link opens the Map.

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import Link from "next/link";
import { useParams, useRouter, useSearchParams } from "next/navigation";
import { useTranslations } from "next-intl";
import { toast } from "sonner";
import { ChevronRight, Sparkles } from "lucide-react";

import { Badge } from "@/components/ui/badge";
import { Button, buttonVariants } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/confirm-dialog";
import { Dialog, DialogContent, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { LoadErrorState } from "@/components/load-error-state";
import { useSectionTab } from "@/components/section-tabs";
import { AgentGuide, agentGroups } from "@/components/coverage/agent-guide";
import { ContainerActions } from "@/components/coverage/container-actions";
import { ProcessView, useCoverage } from "@/components/coverage/coverage-tab";
import { generationErrorText } from "@/components/coverage/generation-errors";
import { GenerationProgress } from "@/components/coverage/generation-progress";
import { ProcessHours } from "@/components/coverage/process-hours";
import { type TodoContext, toFinish } from "@/components/coverage/process-lanes";
import { SkillDialog } from "@/components/coverage/skill-dialog";
import { usePackLabel } from "@/components/coverage/step-meta";
import { StepsEditor } from "@/components/coverage/steps-editor";
import { ToFinish } from "@/components/coverage/to-finish";
import { useSkillWatch } from "@/components/coverage/use-skill-watch";
import { useAuth } from "@/context/auth-context";
import { usePermissions } from "@/hooks/use-permissions";
import { useCostConfirmation } from "@/hooks/use-cost-confirmation";
import { CONTAINER_STATUS_COLOR } from "@/lib/coverage-status";
import { formatDate } from "@/lib/date-format";
import { newClientId } from "@/lib/utils";
import { mainSubjectArea, useSubjectAreaLabel } from "@/lib/subject-areas";
import { ApiError } from "@/lib/api";
import {
  APPLY_WOULD_DISCARD,
  type CoverageStep,
  DECOMPOSITION_ACTION,
  type DecompositionSession,
  type Primitive,
  TODO_KEYS,
  type TodoKey,
  type WorkContainer,
  type WorkStep,
  isSessionRunning,
  workApi,
} from "@/lib/api/work";

const POLL_INTERVAL_MS = 5_000;

/** HRP-1255: about how many characters of the goal the heading shows before
 * "Read more". */
const GOAL_PREVIEW = 100;
/** A closing mark or two past the limit is not worth an ellipsis. */
const GOAL_TAIL = 3;
/** What is not left hanging before the ellipsis: a space, a full stop, a
 * comma, a dash. */
const HANGING = /[\s.,;:…–—-]+$/;
/** A punctuation mark that can close a word. */
const PUNCT = String.raw`[.,;:!?…)\]}»”"'–—-]`;
/** Nothing but closing marks. */
const ONLY_MARKS = new RegExp(String.raw`^(?:\s|${PUNCT})*$`);
/** What follows a whole word: a space, or marks and then a space. A mark with
 * a letter or a digit after it - "12.5", "10:30", "don't", "example.com" -
 * is inside the word, not its end. */
const WORD_END = new RegExp(String.raw`^(?:\s|${PUNCT}+\s)`);

/** The text as the characters a reader sees, one at a time: a flag, an emoji
 * with a skin tone or a letter with its accent is one, however many code
 * points it takes. A browser without `Intl.Segmenter` counts code points. */
function* graphemes(text: string): Generator<string> {
  if (typeof Intl.Segmenter !== "function") return yield* text;
  const segmenter = new Intl.Segmenter(undefined, { granularity: "grapheme" });
  for (const part of segmenter.segment(text)) yield part.segment;
}

/** The goal cut at the last whole word within the preview, or as it is when
 * it fits; `cut` says whether anything was left out. */
function goalPreview(goal: string): { text: string; cut: boolean } {
  // Only the start is read - the preview and the few characters after it
  // that decide the cut: a goal can run to thousands of characters, and
  // this is called on every render.
  const chars: string[] = [];
  for (const char of graphemes(goal)) {
    chars.push(char);
    if (chars.length > GOAL_PREVIEW + GOAL_TAIL) break;
  }
  if (chars.length <= GOAL_PREVIEW) return { text: goal, cut: false };
  // Past the limit: all of the text when it is that short, else its start.
  const tail = chars.slice(GOAL_PREVIEW);
  const after = tail.join("");
  // Only a closing mark past the limit - "...done." - is the goal as it is.
  if (tail.length <= GOAL_TAIL && ONLY_MARKS.test(after)) return { text: goal, cut: false };
  const head = chars.slice(0, GOAL_PREVIEW).join("");
  // A word that ends right at the limit stays whole.
  const words = WORD_END.test(after) ? head : head.replace(/\s+\S*$/, "");
  const whole = words.replace(HANGING, "");
  // A text with no break near the limit - one long word, a link - is cut by
  // characters: dropping the word would leave next to nothing, or a bare
  // ellipsis.
  const kept =
    [...graphemes(whole)].length >= GOAL_PREVIEW / 2 ? whole : head.replace(HANGING, "") || head;
  return { text: `${kept}…`, cut: true };
}

/** The first one is what a bare address - or an old `?tab=` - opens. */
const TABS = ["map", "table", "steps"] as const;

export default function ContainerPage() {
  const { id } = useParams<{ id: string }>();
  // Walking from one process to another keeps this page mounted: without a
  // remount the previous container's steps, session and banner stay on the
  // screen until the new ones load.
  return <ContainerView key={id} id={id} />;
}

/** Writes one query parameter without a round trip to the server. */
function setParam(name: string, value: string | null) {
  const params = new URLSearchParams(window.location.search);
  if (value === null) params.delete(name);
  else params.set(name, value);
  const query = params.toString();
  window.history.replaceState(null, "", query ? `?${query}` : window.location.pathname);
}

function ContainerView({ id }: { id: string }) {
  const t = useTranslations("coverage");
  const tc = useTranslations("common");
  const router = useRouter();
  const searchParams = useSearchParams();
  const tab = useSectionTab(TABS);
  // HRP-830: a hire need drafts a vacancy - `manage` on recruitment.
  const canRunHiring = usePermissions().canManageSection("recruitment");
  // HRP-1192: one poll for the bot instructions being written.
  const skillWatch = useSkillWatch();
  const isDemo = !!useAuth().user?.tenant_is_demo;
  const packLabel = usePackLabel();
  const { cost: generationCost } = useCostConfirmation(DECOMPOSITION_ACTION);

  const [container, setContainer] = useState<WorkContainer | null>(null);
  const [steps, setSteps] = useState<WorkStep[]>([]);
  const [primitives, setPrimitives] = useState<Primitive[]>([]);
  const [session, setSession] = useState<DecompositionSession | null>(null);
  const [failed, setFailed] = useState(false);
  // HRP-853: a 404 - hidden by the access rules or deleted - is "not found".
  const [notFound, setNotFound] = useState(false);
  const [busy, setBusy] = useState(false);
  const [confirmGenerate, setConfirmGenerate] = useState(false);
  // M3: the apply came back 409 - the draft would throw away steps that
  // carry a generated instruction or the company's edits.
  const [confirmForceApply, setConfirmForceApply] = useState(false);
  // HRP-1295: what it would replace - that work (`detail.work`; an older
  // backend does not say, so it counts as yes) and the steps with run
  // reports (`detail.run_steps`).
  const [discard, setDiscard] = useState({ work: true, runSteps: 0 });
  const [aboutOpen, setAboutOpen] = useState(false);
  const [hoursOpen, setHoursOpen] = useState(false);
  const [guideSkill, setGuideSkill] = useState<CoverageStep | null>(null);
  // One key per session: a retried Apply must not create the steps twice.
  const applyKeys = useRef<Map<string, string>>(new Map());
  // W6 (§5.5): the first generation applies itself, once per session.
  const autoApplied = useRef<string | null>(null);

  const { coverage, failed: coverageFailed, load: reloadCoverage, refining } = useCoverage(id, skillWatch);
  // HRP-1281: where most of the process's hours sit, by the steps' areas.
  const areaLabel = useSubjectAreaLabel();
  const mainArea = mainSubjectArea(coverage?.steps ?? []);

  // HRP-1280: which To finish item lights its steps, and which step's panel
  // is open - both in the address, so a link (the list's Next) opens them.
  const [focus, setFocusState] = useState<TodoKey | null>(() => {
    const asked = searchParams.get("focus");
    return TODO_KEYS.includes(asked as TodoKey) ? (asked as TodoKey) : null;
  });
  const [selected, setSelectedState] = useState<string | null>(() => searchParams.get("step"));
  const setFocus = useCallback(
    (key: TodoKey | null) => {
      setFocusState(key);
      setParam("focus", key);
      // To finish points at the steps: from the Steps tab, go to the map.
      if (key && tab === "steps") setParam("tab", "map");
    },
    [tab],
  );
  const setSelected = useCallback((stepId: string | null) => {
    setSelectedState(stepId);
    setParam("step", stepId);
  }, []);

  const load = useCallback(async () => {
    try {
      const [c, s, p, latest] = await Promise.all([
        workApi.getContainer(id),
        workApi.listSteps(id),
        workApi.listPrimitives(),
        workApi.latestDecomposition(id),
      ]);
      setContainer(c);
      setSteps(s);
      setPrimitives(p);
      setSession(latest);
      setFailed(false);
      setNotFound(false);
    } catch (err) {
      if (err instanceof ApiError && err.status === 404) setNotFound(true);
      else setFailed(true);
    }
  }, [id]);

  useEffect(() => {
    void load();
  }, [load]);

  // The banner follows the run by polling: WS delivery is best-effort. A
  // run that ends elsewhere (another admin applied or cancelled it) is
  // followed by a full reload so the steps match the record.
  const sessionId = session?.id;
  const sessionStatus = session?.status;
  useEffect(() => {
    if (!sessionId || !sessionStatus || !["pending", "running"].includes(sessionStatus)) {
      return;
    }
    let stale = false;
    const timer = window.setInterval(async () => {
      try {
        const next = await workApi.latestDecomposition(id);
        if (stale) return;
        setSession(next);
        if (next && !isSessionRunning(next) && next.status !== "ready") void load();
      } catch {
        // keep the last snapshot; the next tick retries
      }
    }, POLL_INTERVAL_MS);
    return () => {
      stale = true;
      window.clearInterval(timer);
    };
  }, [id, sessionId, sessionStatus, load]);

  // HRP-810: the process says what this caller may do with it.
  const access = container?.my_access ?? "read";
  // HRP-1286: an archived process is history - read-only, and the page
  // asks for nothing.
  const archived = container?.status === "archived";
  const canEdit = access !== "read" && !archived;
  // The bot registry and the hire handoff stay with the section's roles.
  const canManageSection = access === "manage";

  // §5.5: on the first generation there is nothing to replace, so the
  // Apply gate is a question with one answer: it applies itself. The gate
  // survives only on a regeneration, where the steps are about to go.
  const readyId = session?.status === "ready" ? session.id : null;
  useEffect(() => {
    if (readyId === null) return;
    // Decided once, when the run becomes ready - not re-evaluated as the
    // step list changes, or deleting the last step would apply a draft
    // behind the user.
    if (autoApplied.current === readyId) return;
    autoApplied.current = readyId;
    if (steps.length > 0 || !canEdit) return;
    void applyGeneration();
    // ``applyGeneration`` is re-created on every render; the ref above
    // already makes this fire once per session.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [readyId, steps.length, canEdit]);

  async function generate() {
    setConfirmGenerate(false);
    setBusy(true);
    try {
      setSession(await workApi.startDecomposition(id));
    } catch (err) {
      toast.error(err instanceof Error ? err.message : t("saveFailed"));
    } finally {
      setBusy(false);
    }
  }

  /** Asks first when steps would be replaced or the run costs credits -
   * the price is said there and nowhere else on the screen. */
  function askToGenerate() {
    if (steps.length > 0 || generationCost !== null) setConfirmGenerate(true);
    else void generate();
  }

  async function applyGeneration(force = false) {
    if (!session) return;
    setBusy(true);
    try {
      let key = applyKeys.current.get(session.id);
      if (!key) {
        key = newClientId();
        applyKeys.current.set(session.id, key);
      }
      await workApi.applyDecomposition(session.id, key, force);
      const [c, s, latest] = await Promise.all([
        workApi.getContainer(id),
        workApi.listSteps(id),
        workApi.latestDecomposition(id),
      ]);
      setContainer(c);
      setSteps(s);
      setSession(latest);
      setSelected(null);
      void reloadCoverage();
      setConfirmForceApply(false);
      toast.success(t("appliedToast", { count: s.length }));
    } catch (err) {
      // Not an error to report: the steps about to be lost are worth a
      // question, and the answer comes back as ``force``.
      if (err instanceof ApiError && err.code === APPLY_WOULD_DISCARD) {
        const detail = err.detail as { run_steps?: unknown; work?: unknown } | null;
        setDiscard({
          work: typeof detail?.work === "boolean" ? detail.work : true,
          runSteps: typeof detail?.run_steps === "number" ? detail.run_steps : 0,
        });
        setConfirmForceApply(true);
      } else {
        toast.error(err instanceof Error ? err.message : t("saveFailed"));
      }
    } finally {
      setBusy(false);
    }
  }

  async function discardGeneration() {
    if (!session) return;
    setBusy(true);
    try {
      setSession(await workApi.cancelDecomposition(session.id));
    } catch (err) {
      toast.error(err instanceof Error ? err.message : t("saveFailed"));
    } finally {
      setBusy(false);
    }
  }

  const ctx: TodoContext | null = useMemo(
    () => coverage && { botsRequired: !isDemo },
    [coverage, isDemo],
  );
  const items = useMemo(() => (coverage && ctx ? toFinish(coverage.steps, ctx) : []), [coverage, ctx]);
  // An item closed while it is lit lights nothing: the focus goes with it,
  // in the address too, or every card would stay faded.
  const activeFocus = items.find((i) => i.key === focus)?.stepIds.length ? focus : null;
  useEffect(() => {
    if (coverage && focus && !activeFocus) setFocus(null);
  }, [coverage, focus, activeFocus, setFocus]);

  if (notFound) {
    return (
      <div
        className="rounded-lg border border-dashed p-12 text-center text-muted-foreground"
        data-testid="coverage-detail-not-found"
      >
        <p>{t("notFound")}</p>
        <Link
          href="/coverage"
          className={`${buttonVariants({ variant: "outline", size: "sm" })} mt-4`}
          data-testid="coverage-detail-not-found-link"
        >
          {t("backToList")}
        </Link>
      </div>
    );
  }
  if (failed) {
    return <LoadErrorState onRetry={load} testIdPrefix="coverage-detail" />;
  }
  if (!container) {
    return <div className="py-12 text-center text-muted-foreground">{tc("loading")}</div>;
  }

  const showBanner =
    session !== null && ["pending", "running", "ready", "error"].includes(session.status);
  const draftedCount = session?.payload?.steps.length ?? 0;
  const hasCoverage = !!coverage && coverage.steps.length > 0 && !!ctx;
  const openItems = items.reduce((sum, i) => sum + i.stepIds.length, 0);
  // What the bot kit holds (`bundle.build`): the ready instructions of the
  // steps AI takes - one of a step given to a person, or left without an AI
  // role, is not in it, and must not light the download.
  const readyInstructions = agentGroups(coverage?.steps ?? []).reduce((sum, group) => sum + group.ready, 0);
  // The instruction item's steps that can start now: one being written
  // would be refused (409) and over-quote the total.
  const instructionSteps = new Set(items.find((i) => i.key === "instructions")?.stepIds);
  const pendingInstructions = (coverage?.steps ?? [])
    .filter((s) => instructionSteps.has(s.step_id) && s.skill_status !== "generating")
    .map((s) => s.step_id);
  const owner = container.owner?.name;
  const goal = container.goal?.trim() || container.description?.trim() || "";
  const preview = goalPreview(goal);
  // "Read more" opens the whole goal and description: offered while the
  // heading leaves some of them out - a cut text, or a description behind
  // the goal.
  const more = preview.cut || (!!container.goal?.trim() && !!container.description?.trim());
  // HRP-1255: N steps · Owner: Full name · Created yyyy-mm-dd.
  const meta = [
    steps.length > 0 && t("metaSteps", { count: steps.length }),
    owner && t("metaOwner", { name: owner }),
    t("metaCreated", { date: formatDate(container.created_at) }),
  ].filter(Boolean);

  const view = (kind: "map" | "table") =>
    coverageFailed ? (
      <LoadErrorState onRetry={reloadCoverage} testIdPrefix="coverage-coverage" />
    ) : !coverage ? (
      <div className="py-12 text-center text-muted-foreground">{tc("loading")}</div>
    ) : !hasCoverage || !ctx ? (
      <div className="rounded-lg border border-dashed p-8 text-center" data-testid="coverage-coverage-empty">
        <p className="font-medium">{t("noStepsTitle")}</p>
        {/* How to get steps is not said of an archived process. */}
        {!archived && (
          <p className="mt-1 text-sm text-muted-foreground">
            {container.description
              ? t(canEdit ? "coverageEmptyGenerate" : "coverageEmptyText")
              : t("noStepsNoDescription")}
          </p>
        )}
      </div>
    ) : (
      <div className="space-y-4">
        <ProcessView
          view={kind}
          containerId={id}
          coverage={coverage}
          ctx={ctx}
          steps={steps}
          primitives={primitives}
          canEdit={canEdit}
          canOpenHireNeed={canEdit && canManageSection && canRunHiring}
          canRegisterAgent={canEdit && canManageSection}
          focus={activeFocus}
          openItems={openItems}
          selected={selected}
          onSelect={setSelected}
          onStepsChanged={setSteps}
          onReload={() => void reloadCoverage()}
          hoursOpen={hoursOpen}
          onHoursOpen={setHoursOpen}
          archived={archived}
        />
        <AgentGuide
          steps={coverage.steps}
          canEdit={canEdit}
          archived={archived}
          canRegisterAgent={canEdit && canManageSection}
          packLabel={packLabel}
          onSkill={setGuideSkill}
          onChanged={() => void reloadCoverage()}
        />
      </div>
    );

  return (
    <div className="space-y-6" data-testid="coverage-detail">
      <div className="space-y-1.5">
        <div className="flex items-start gap-3">
          {/* HRP-1255: the type and the status right after the title, on its
              line. */}
          <div className="flex min-w-0 flex-1 flex-wrap items-center gap-x-3 gap-y-1">
            <h1 className="min-w-0 text-2xl font-semibold tracking-tight" data-testid="coverage-detail-title">
              {container.title}
            </h1>
            <Badge variant="outline">{t(`type_${container.type}`)}</Badge>
            <Badge
              className={CONTAINER_STATUS_COLOR[container.status]}
              data-testid="coverage-detail-status"
              data-status={container.status}
            >
              {t(`status_${container.status}`)}
            </Badge>
            {/* A draft keeps every step preliminary until it is accepted, and
                accepting lives on the Steps tab: say where. */}
            {container.status === "draft" && steps.length > 0 && canEdit && tab !== "steps" && (
              <button
                type="button"
                className="text-xs text-indigo-700 underline-offset-4 hover:underline dark:text-indigo-300"
                onClick={() => setParam("tab", "steps")}
                data-testid="coverage-detail-accept-hint"
              >
                {t("acceptStepsHint")}
              </button>
            )}
          </div>
          {/* HRP-1228: Edit, Access, Archive and Delete behind a kebab; HRP-1280:
              a new breakdown too. */}
          <ContainerActions
            container={container}
            testIdPrefix="coverage-btn"
            disabled={busy}
            onChanged={(updated) => {
              if (!updated) return void load();
              setContainer(updated);
              // HRP-1286: into the archive or out of it - what the steps
              // offer follows the status, so the coverage is read again.
              if (updated.status !== container.status) void reloadCoverage();
            }}
            onDeleted={() => router.push("/coverage")}
            onBusyChange={setBusy}
            onRegenerate={canEdit && !showBanner && steps.length > 0 && container.description ? askToGenerate : undefined}
          />
        </div>
        <p className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-muted-foreground">
          <span data-testid="coverage-detail-meta">{meta.join(" · ")}</span>
          {mainArea && (
            <Badge variant="outline" data-testid="coverage-detail-subject-area">
              {t("metaSubjectArea", { area: areaLabel(mainArea) })}
            </Badge>
          )}
        </p>
        {/* About a hundred characters of the goal, the rest behind a link. */}
        <p className="text-sm text-muted-foreground" data-testid="coverage-detail-goal">
          {preview.text || "—"}
          {more && (
            <>
              {" "}
              <button
                type="button"
                className="whitespace-nowrap text-indigo-700 underline-offset-4 hover:underline dark:text-indigo-300"
                onClick={() => setAboutOpen(true)}
                data-testid="coverage-detail-description-toggle"
              >
                {t("readMore")}
              </button>
            </>
          )}
        </p>
      </div>

      {canEdit && !showBanner && container.description && steps.length === 0 && (
        <Button disabled={busy} onClick={askToGenerate} data-testid="coverage-btn-generate">
          <Sparkles className="size-4" />
          {t("generateSteps")}
        </Button>
      )}

      {showBanner && session && (
        <div
          className="space-y-3 rounded-lg border bg-muted/40 p-3"
          data-testid="coverage-banner-generating"
          data-status={session.status}
          data-phase={session.phase ?? undefined}
        >
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div className="min-w-64 flex-1 text-sm">
              {isSessionRunning(session) && (
                <GenerationProgress
                  phase={session.phase === "classifying" ? 2 : 1}
                  phases={2}
                  startedAt={session.created_at}
                  caption={t(session.phase === "classifying" ? "generatingClassifying" : "generating")}
                  testId="coverage-generation-progress"
                />
              )}
              {session.status === "ready" && <span>{t("generationReady", { count: draftedCount })}</span>}
              {session.status === "error" && (
                <span className="text-destructive" data-testid="coverage-banner-error">
                  {generationErrorText(t, session.error_code, session.error_message, "generationFailed")}
                </span>
              )}
            </div>
            {canEdit && (
              <div className="flex gap-2">
                {session.status === "ready" && (
                  <Button size="sm" disabled={busy} onClick={() => void applyGeneration()} data-testid="coverage-btn-apply-generation">
                    {t("applyGeneration")}
                  </Button>
                )}
                {session.status === "error" && (
                  <Button size="sm" variant="outline" disabled={busy} onClick={generate} data-testid="coverage-btn-retry-generation">
                    {t("tryAgain")}
                  </Button>
                )}
                {session.status !== "error" && (
                  <Button size="sm" variant="ghost" disabled={busy} onClick={discardGeneration} data-testid="coverage-btn-discard-generation">
                    {t("discardGeneration")}
                  </Button>
                )}
                {session.status === "error" && (
                  <Button size="sm" variant="ghost" disabled={busy} onClick={discardGeneration} data-testid="coverage-btn-dismiss-generation">
                    {t("dismiss")}
                  </Button>
                )}
              </div>
            )}
          </div>

          {/* §5.13: the gate only survives on a regeneration, and that is
              exactly where "what am I about to lose" needs an answer. */}
          {session.status === "ready" && steps.length > 0 && (
            <details className="group" data-testid="coverage-draft-preview">
              <summary className="flex w-fit cursor-pointer list-none items-center gap-1 text-sm text-indigo-700 dark:text-indigo-300 underline-offset-4 hover:underline [&::-webkit-details-marker]:hidden">
                <ChevronRight
                  aria-hidden="true"
                  className="size-4 shrink-0 transition-transform group-open:rotate-90"
                  data-testid="coverage-draft-preview-chevron"
                />
                {t("draftPreviewOpen", { from: steps.length, to: draftedCount })}
              </summary>
              <div className="mt-3 grid gap-4 sm:grid-cols-2">
                <DraftColumn
                  title={t("draftCurrent", { count: steps.length })}
                  titles={steps.map((s) => s.title)}
                  testId="coverage-draft-current"
                />
                <DraftColumn
                  title={t("draftProposed", { count: draftedCount })}
                  titles={(session.payload?.steps ?? []).map((s) => s.title)}
                  testId="coverage-draft-proposed"
                />
              </div>
            </details>
          )}
        </div>
      )}

      {refining && (
        <div className="rounded-lg border bg-muted/40 p-3 text-sm" data-testid="coverage-mapping-pending">
          {t("mappingPending")}
        </div>
      )}

      {hasCoverage && coverage && (
        <div className="grid gap-4 lg:grid-cols-[minmax(0,2fr)_minmax(0,1fr)]">
          <ProcessHours
            coverage={coverage}
            onEditHours={
              canEdit
                ? () => {
                    // The editor lives with the map and the table.
                    if (tab === "steps") setParam("tab", "map");
                    setHoursOpen(true);
                  }
                : undefined
            }
          />
          <ToFinish
            containerId={id}
            items={items}
            focus={activeFocus}
            onFocus={setFocus}
            readyInstructions={readyInstructions}
            pendingInstructions={canEdit ? pendingInstructions : []}
            onQueued={() => void reloadCoverage()}
            archived={archived}
          />
        </div>
      )}

      <Tabs
        defaultValue={TABS[0]}
        value={tab}
        // The History API, not the router: all three tabs are on the page
        // already, and a switch must not wait for the server.
        onValueChange={(next) => setParam("tab", next)}
      >
        <TabsList>
          <TabsTrigger value="map" data-testid="coverage-tab-map">
            {t("tabMap")}
          </TabsTrigger>
          <TabsTrigger value="table" data-testid="coverage-tab-table">
            {t("tabTable")}
          </TabsTrigger>
          <TabsTrigger value="steps" data-testid="coverage-tab-steps">
            {t("tabStepsCount", { count: steps.length })}
          </TabsTrigger>
        </TabsList>

        <TabsContent value="map" className="pt-4">
          {tab === "map" && view("map")}
        </TabsContent>
        <TabsContent value="table" className="pt-4">
          {tab === "table" && view("table")}
        </TabsContent>

        <TabsContent value="steps" className="space-y-4 pt-4">
          {steps.length === 0 && !showBanner ? (
            <div className="rounded-lg border border-dashed p-8 text-center" data-testid="coverage-steps-empty">
              <p className="font-medium">{t("noStepsTitle")}</p>
              {!archived && (
                <p className="mt-1 text-sm text-muted-foreground">
                  {container.description ? t("noStepsText") : t("noStepsNoDescription")}
                </p>
              )}
            </div>
          ) : null}

          <StepsEditor
            containerId={id}
            steps={steps}
            primitives={primitives}
            canEdit={canEdit}
            canAccept={canEdit}
            onStepsChange={(update) => {
              setSteps(update);
              void reloadCoverage();
            }}
            onAccepted={() => {
              void load();
              void reloadCoverage();
            }}
          />
        </TabsContent>
      </Tabs>

      {aboutOpen && (
        <Dialog open onOpenChange={setAboutOpen}>
          <DialogContent className="sm:max-w-2xl" data-testid="coverage-detail-about">
            <DialogHeader>
              <DialogTitle>{container.title}</DialogTitle>
            </DialogHeader>
            <div className="max-h-[70vh] space-y-4 overflow-y-auto text-sm">
              <section data-testid="coverage-detail-about-goal">
                <h2 className="mb-1 text-xs font-semibold uppercase tracking-wide">{t("goalTitle")}</h2>
                <p className="whitespace-pre-line break-words text-muted-foreground">{container.goal?.trim() || "—"}</p>
              </section>
              <section data-testid="coverage-detail-description">
                <h2 className="mb-1 text-xs font-semibold uppercase tracking-wide">{t("fieldDescription")}</h2>
                <p className="whitespace-pre-line break-words text-muted-foreground">{container.description?.trim() || "—"}</p>
              </section>
            </div>
          </DialogContent>
        </Dialog>
      )}

      {guideSkill && (
        <SkillDialog
          key={guideSkill.step_id}
          step={guideSkill}
          canEdit={canEdit}
          onClose={() => setGuideSkill(null)}
          onChanged={() => void reloadCoverage()}
        />
      )}

      <ConfirmDialog
        open={confirmGenerate}
        onOpenChange={setConfirmGenerate}
        title={steps.length > 0 ? t("regenerateSteps") : t("generateSteps")}
        description={[
          steps.length > 0 ? t("regenerateConfirm", { count: steps.length }) : t("generateConfirm"),
          // HRP-1313: no price on the demo's own process, unchanged - its
          // steps are prepared and nothing is charged for them.
          generationCost !== null && !container.preset_breakdown
            ? t("costNote", { cost: generationCost })
            : "",
        ]
          .filter(Boolean)
          .join(" ")}
        onConfirm={generate}
        confirmLabel={t("generateSteps")}
        confirmVariant="default"
        confirmTestId="coverage-generate-confirm"
      />

      <ConfirmDialog
        open={confirmForceApply}
        onOpenChange={setConfirmForceApply}
        title={t("applyForceTitle")}
        description={[
          // Never an empty question: with neither said, the work is.
          (discard.work || discard.runSteps === 0) && t("applyForceInstructions"),
          discard.runSteps > 0 && t("applyForceRuns", { count: discard.runSteps }),
        ]
          .filter(Boolean)
          .join(" ")}
        onConfirm={() => void applyGeneration(true)}
        loading={busy}
        confirmLabel={t("applyGeneration")}
        confirmTestId="coverage-apply-force-confirm"
        cancelTestId="coverage-apply-force-cancel"
      />
    </div>
  );
}

function DraftColumn({ title, titles, testId }: { title: string; titles: string[]; testId: string }) {
  return (
    <div data-testid={testId}>
      <p className="text-xs font-medium text-muted-foreground">{title}</p>
      <ol className="mt-1 space-y-0.5 text-sm">
        {titles.map((step, i) => (
          <li key={`${i}-${step}`} className="flex gap-2">
            <span className="w-5 shrink-0 tabular-nums text-muted-foreground">{i + 1}</span>
            <span>{step}</span>
          </li>
        ))}
      </ol>
    </div>
  );
}
