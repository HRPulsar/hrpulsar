"use client";

import {
  type ReactNode,
  useCallback,
  useEffect,
  useEffectEvent,
  useRef,
  useState,
} from "react";
import Link from "next/link";
import { useParams, useRouter } from "next/navigation";
import { useTranslations } from "next-intl";
import { ChevronDown, Copy, Download, Lock, Pencil, Trash2, Upload } from "lucide-react";
import { toast } from "sonner";

import { SkillAccessDialog } from "@/components/bot-skills/access-dialog";
import { EditSkillDialog } from "@/components/bot-skills/edit-dialog";
import { SkillProcess, SOURCE_LABEL } from "@/components/bot-skills/skill-origin";
import { UploadSkillDialog } from "@/components/bot-skills/upload-dialog";
import { UseInSystem } from "@/components/bot-skills/use-in-system";
import { SkillVersionList } from "@/components/bot-skills/version-list";
import { ConfirmDialog } from "@/components/confirm-dialog";
import { LoadErrorState } from "@/components/load-error-state";
import { Badge } from "@/components/ui/badge";
import { Button, buttonVariants } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { ApiError, errorText } from "@/lib/api";
import {
  type BotSkill,
  type BotSkillVersion,
  type BotSkillVersionText,
  type SkillAccessLevel,
  botSkillsApi,
  saveSkillFile,
} from "@/lib/api/bot-skills";
import { copyText } from "@/lib/copy-text";

interface Card {
  skill: BotSkill;
  versions: BotSkillVersion[];
  opened: BotSkillVersionText;
  /** Read by Open: its text goes to the screen. */
  show: boolean;
}

/** The dialogs that hold somebody's input keep what they started from: they
 * outlive the card when a re-read finds the skill gone. */
type OpenDialog =
  | { kind: "edit"; version: BotSkillVersionText; isCurrent: boolean }
  | { kind: "upload"; skill: BotSkill }
  | { kind: "restore"; version: number }
  | { kind: "access" }
  | { kind: "delete" };

/** The server says so when the skill, or the right to it, is no longer what
 * the card shows. */
const CARD_IS_STALE = [403, 404, 409];

/** Who changes the access. */
const SHARES: SkillAccessLevel[] = ["admin", "owner"];

export default function BotSkillPage() {
  const { id } = useParams<{ id: string }>();
  return <SkillCard key={id} id={id} />;
}

function Fact({ label, testId, children }: { label: string; testId: string; children: ReactNode }) {
  return (
    <div className="flex gap-1.5">
      <dt className="text-muted-foreground">{label}</dt>
      <dd className="min-w-0 wrap-anywhere" data-testid={testId}>
        {children}
      </dd>
    </div>
  );
}

/** HRP-1361: one skill - the text of a version, the history, and what the
 * reader may do with it (`my_access`, decided by the server). */
function SkillCard({ id }: { id: string }) {
  const t = useTranslations("botSkills");
  const tc = useTranslations("common");
  const router = useRouter();

  const [card, setCard] = useState<Card | null>(null);
  const [notFound, setNotFound] = useState(false);
  const [failed, setFailed] = useState(false);
  const [dialog, setDialog] = useState<OpenDialog | null>(null);
  const [menuOpen, setMenuOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  // Only the latest question's answer is applied.
  const requestRef = useRef(0);
  // Which version the card shows, null for "the current one, whichever it
  // is"; undefined while there is no card.
  const shown = useRef<number | null | undefined>(undefined);
  // The state disables a button only after a render; two clicks may come
  // before it.
  const acting = useRef(false);
  const heading = useRef<HTMLHeadingElement>(null);
  const preview = useRef<HTMLPreElement>(null);

  /** Reads the whole card again; without `version`, on the one shown.
   * `show` brings the text to the screen: on a phone it is above the list
   * of versions, and Open would seem to do nothing. */
  const load = useCallback(
    async (version: number | null = shown.current ?? null, show = false) => {
      const request = ++requestRef.current;
      try {
        const [skill, versions] = await Promise.all([
          botSkillsApi.get(id),
          botSkillsApi.listVersions(id),
        ]);
        const opened = await botSkillsApi.getVersion(id, version ?? skill.current_version);
        if (request !== requestRef.current) return;
        shown.current = version;
        setCard({ skill, versions, opened, show });
        setNotFound(false);
        // Hidden only, it would pop up by itself once the right is back.
        if (!SHARES.includes(skill.my_access)) {
          setDialog((now) => (now?.kind === "access" ? null : now));
        }
        if (skill.my_access !== "admin") setMenuOpen(false);
        setFailed(false);
      } catch (err) {
        if (request !== requestRef.current) return;
        if (err instanceof ApiError && err.status === 404) setNotFound(true);
        else if (shown.current === undefined) setFailed(true);
        // What is on the screen stays.
        else toast.error(errorText(err, tc("loadFailed")));
      }
    },
    [id, tc],
  );

  useEffect(() => {
    void load();
  }, [load]);

  // A dialog or the menu opened while the version was on its way keeps the
  // focus: typing in it must not end up on the page below.
  const bringToScreen = useEffectEvent(() => {
    if (dialog || menuOpen) return;
    heading.current?.focus({ preventScroll: true });
    heading.current?.scrollIntoView({ block: "nearest" });
  });
  useEffect(() => {
    if (card?.show) bringToScreen();
  }, [card]);

  /** After a refusal: re-reads the card when the answer says it is stale. */
  const rereadOn = useCallback(
    (err: unknown): boolean => {
      const stale = err instanceof ApiError && CARD_IS_STALE.includes(err.status);
      if (stale) void load();
      return stale;
    },
    [load],
  );

  /** With `leaving`, a success keeps the lock: the page is on its way out. */
  async function act(work: () => Promise<void>, failure: string, leaving = false) {
    if (acting.current) return;
    acting.current = true;
    setBusy(true);
    try {
      await work();
      if (leaving) return;
    } catch (err) {
      toast.error(errorText(err, failure));
      if (rereadOn(err)) setDialog(null);
    }
    acting.current = false;
    setBusy(false);
  }

  // Not an act(): it changes nothing, so it neither waits nor holds a dialog.
  async function download(version: number) {
    try {
      saveSkillFile(await botSkillsApi.downloadVersion(id, version));
    } catch (err) {
      toast.error(errorText(err, tc("loadFailed")));
      rereadOn(err);
    }
  }

  async function copy(text: string) {
    if (await copyText(text, preview.current)) toast.success(t("copied"));
    else toast.error(t("copyFailed"));
  }

  const makeCurrent = (version: number) =>
    act(async () => {
      const skill = await botSkillsApi.restoreVersion(id, version);
      toast.success(t("versionPublished", { version: skill.current_version }));
      setDialog(null);
      await load(null);
    }, t("actionFailed"));

  const remove = (title: string) =>
    act(async () => {
      await botSkillsApi.remove(id);
      toast.success(t("deleted", { title }));
      router.replace("/bot-skills");
    }, t("actionFailed"), true);

  function published() {
    setDialog(null);
    void load(null);
  }

  let main: ReactNode;
  if (notFound) {
    main = (
      <div
        className="rounded-lg border border-dashed p-12 text-center text-muted-foreground"
        data-testid="bot-skill-not-found"
      >
        <p>{t("notFound")}</p>
        <Link
          href="/bot-skills"
          className={`${buttonVariants({ variant: "outline", size: "sm" })} mt-4`}
          data-testid="bot-skill-not-found-link"
        >
          {t("backToList")}
        </Link>
      </div>
    );
  } else if (!card) {
    main = failed ? (
      <LoadErrorState
        onRetry={() => {
          setFailed(false);
          void load();
        }}
        testIdPrefix="bot-skill"
      />
    ) : (
      <div className="py-12 text-center text-muted-foreground">{tc("loading")}</div>
    );
  } else {
    const { skill, versions, opened } = card;
    const isAdmin = skill.my_access === "admin";
    const canShare = SHARES.includes(skill.my_access);
    const canEdit = canShare || skill.my_access === "edit";
    const isCurrent = opened.version === skill.current_version;
    const openAccess = () => setDialog({ kind: "access" });
    main = (
      <div className="space-y-6">
        <div className="flex flex-wrap items-start justify-between gap-4">
          <div className="min-w-0 space-y-2">
            <div className="flex flex-wrap items-center gap-2">
              <h1
                className="text-2xl font-semibold wrap-anywhere"
                data-testid="bot-skill-heading"
              >
                {skill.title}
              </h1>
              <Badge variant="outline" data-testid="bot-skill-source">
                {t(SOURCE_LABEL[skill.source])}
              </Badge>
            </div>
            <p className="font-mono text-sm text-muted-foreground wrap-anywhere" data-testid="bot-skill-name">
              {skill.name}
            </p>
            <dl className="flex flex-wrap gap-x-6 gap-y-1 text-sm">
              <Fact label={t("colProcess")} testId="bot-skill-process">
                <SkillProcess skill={skill} />
              </Fact>
              <Fact label={t("owner")} testId="bot-skill-owner">
                {skill.owner?.name || "—"}
              </Fact>
              <Fact label={t("visibility")} testId="bot-skill-visibility">
                {skill.visibility === "company" ? t("visibilityCompany") : t("visibilityRestricted")}
              </Fact>
            </dl>
          </div>
          <div className="flex flex-wrap gap-2">
            <Button
              variant="outline"
              onClick={() => void copy(opened.handed_out)}
              data-testid="bot-skill-btn-copy"
            >
              <Copy className="size-4" />
              {t("copy")}
            </Button>
            <Button
              variant="outline"
              onClick={() => void download(opened.version)}
              data-testid="bot-skill-btn-download"
            >
              <Download className="size-4" />
              {t("downloadFile")}
            </Button>
            {canEdit && (
              <>
                <Button
                  variant="outline"
                  onClick={() => setDialog({ kind: "upload", skill })}
                  data-testid="bot-skill-btn-upload"
                >
                  <Upload className="size-4" />
                  {t("uploadVersion")}
                </Button>
                <Button
                  variant="outline"
                  onClick={() => setDialog({ kind: "edit", version: opened, isCurrent })}
                  data-testid="bot-skill-btn-edit"
                >
                  <Pencil className="size-4" />
                  {t("edit")}
                </Button>
              </>
            )}
            {canShare && (
              <Button variant="outline" onClick={openAccess} data-testid="bot-skill-btn-access">
                <Lock className="size-4" />
                {t("access")}
              </Button>
            )}
            {isAdmin && (
              <DropdownMenu open={menuOpen} onOpenChange={setMenuOpen}>
                <DropdownMenuTrigger
                  render={
                    <Button variant="outline" data-testid="bot-skill-btn-actions">
                      {t("colActions")}
                      <ChevronDown className="size-4" />
                    </Button>
                  }
                />
                <DropdownMenuContent align="end">
                  <DropdownMenuItem
                    variant="destructive"
                    onClick={() => setDialog({ kind: "delete" })}
                    data-testid="bot-skill-btn-delete"
                  >
                    <Trash2 />
                    {tc("delete")}
                  </DropdownMenuItem>
                </DropdownMenuContent>
              </DropdownMenu>
            )}
          </div>
        </div>

        <div className="grid items-start gap-6 lg:grid-cols-[minmax(0,1fr)_20rem]">
          <section className="min-w-0 space-y-3 rounded-xl border bg-card p-4">
            <h2
              ref={heading}
              tabIndex={-1}
              className="scroll-mt-4 font-medium"
              data-testid="bot-skill-opened"
            >
              {t("versionNumber", { version: opened.version })}
            </h2>
            {!isCurrent && (
              <p className="rounded-md bg-muted p-3 text-sm" data-testid="bot-skill-not-current">
                {t("notCurrent", { version: opened.version, current: skill.current_version })}
              </p>
            )}
            <pre
              ref={preview}
              className="max-h-[70vh] overflow-auto rounded-md border bg-muted/40 p-3 text-xs whitespace-pre-wrap wrap-anywhere"
              data-testid="bot-skill-preview"
            >
              {opened.handed_out}
            </pre>
          </section>
          <div className="space-y-6">
            <section className="space-y-3 rounded-xl border bg-card p-4">
              <h2 className="font-medium">{t("versionsTitle")}</h2>
              <SkillVersionList
                versions={versions}
                current={skill.current_version}
                opened={opened.version}
                onOpen={(version) => void load(version, true)}
                onDownload={(version) => void download(version)}
                onMakeCurrent={
                  canEdit ? (version) => setDialog({ kind: "restore", version }) : undefined
                }
              />
            </section>
            <UseInSystem
              restricted={skill.visibility === "restricted"}
              onOpenAccess={canShare ? openAccess : undefined}
            />
          </div>
        </div>

        {dialog?.kind === "access" && (
          <SkillAccessDialog
            skill={skill}
            onClose={() => {
              setDialog(null);
              // Saved or not: the visibility above comes from the server.
              void load();
            }}
            onOwnerChanged={() => void load()}
            onRefused={rereadOn}
          />
        )}
        {dialog?.kind === "restore" && (
          <ConfirmDialog
            open
            onOpenChange={(open) => !open && !busy && setDialog(null)}
            title={t("makeCurrentTitle", { version: dialog.version })}
            description={t("makeCurrentText", { version: dialog.version })}
            confirmLabel={t("makeCurrent")}
            confirmVariant="default"
            loading={busy}
            onConfirm={() => void makeCurrent(dialog.version)}
            confirmTestId="bot-skill-btn-make-current-confirm"
          />
        )}
        {dialog?.kind === "delete" && (
          <ConfirmDialog
            open
            onOpenChange={(open) => !open && !busy && setDialog(null)}
            title={t("deleteTitle", { title: skill.title })}
            description={
              // An uploaded skill has no step, and a deleted step keeps nothing.
              skill.step_id === null
                ? t("deleteText")
                : `${t("deleteText")} ${t("deleteStepText")}`
            }
            loading={busy}
            onConfirm={() => void remove(skill.title)}
            confirmTestId="bot-skill-btn-delete-confirm"
          />
        )}
      </div>
    );
  }

  return (
    <>
      {main}
      {dialog?.kind === "edit" && (
        <EditSkillDialog
          skillId={id}
          version={dialog.version}
          isCurrent={dialog.isCurrent}
          onClose={() => setDialog(null)}
          onSaved={published}
          onRefused={rereadOn}
        />
      )}
      {dialog?.kind === "upload" && (
        <UploadSkillDialog
          skill={dialog.skill}
          onClose={() => setDialog(null)}
          onUploaded={published}
          onRefused={rereadOn}
        />
      )}
    </>
  );
}
