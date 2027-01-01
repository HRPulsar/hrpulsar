"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useTranslations } from "next-intl";
import { Download, Search, Upload, X } from "lucide-react";
import { toast } from "sonner";

import { SkillProcess, SOURCE_LABEL } from "@/components/bot-skills/skill-origin";
import { UploadSkillDialog } from "@/components/bot-skills/upload-dialog";
import { LoadErrorState } from "@/components/load-error-state";
import { Badge } from "@/components/ui/badge";
import { Button, buttonVariants } from "@/components/ui/button";
import { Hint } from "@/components/ui/hint";
import { Input } from "@/components/ui/input";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { usePermissions } from "@/hooks/use-permissions";
import { errorText } from "@/lib/api";
import {
  type BotSkill,
  type BotSkillList,
  type SkillSource,
  botSkillsApi,
  saveSkillFile,
} from "@/lib/api/bot-skills";
import { type WorkContainer, workApi } from "@/lib/api/work";
import { formatDate } from "@/lib/date-format";

const ALL = "all";
const SEARCH_PAUSE_MS = 300;

interface Loaded {
  items: BotSkill[];
  total: number;
  /** How many rows the server has given: where the next page starts. */
  read: number;
  /** Whether a search or a filter was in the question: an empty answer
   * means "nothing found" with one and "no skills yet" without. */
  filtered: boolean;
  /** The question these rows answer. While a newer one waits for its first
   * page, they stay on the screen but have no next page. */
  answers: Ask;
}

type Ask = (skip: number) => Promise<BotSkillList>;

function FilterSelect({
  value,
  options,
  label,
  onChange,
  testId,
}: {
  value: string;
  options: { value: string; label: string }[];
  label: string;
  onChange: (value: string) => void;
  testId: string;
}) {
  return (
    <Select value={value} items={options} onValueChange={onChange}>
      <SelectTrigger className="w-44" aria-label={label} data-testid={testId}>
        <SelectValue />
      </SelectTrigger>
      <SelectContent>
        {options.map((o) => (
          <SelectItem key={o.value} value={o.value} data-testid={`${testId}-${o.value}`}>
            {o.label}
          </SelectItem>
        ))}
      </SelectContent>
    </Select>
  );
}

/** HRP-1361: the team's library of `SKILL.md` files. The server searches and
 * filters; the page only asks and shows. */
export default function BotSkillsPage() {
  const t = useTranslations("botSkills");
  const tc = useTranslations("common");
  const tSections = useTranslations("sections");
  const router = useRouter();
  const { canViewCoverage } = usePermissions();

  const [search, setSearch] = useState("");
  // What the server is asked for: the search once the typing pauses.
  const [query, setQuery] = useState("");
  const [source, setSource] = useState<string>(ALL);
  const [processId, setProcessId] = useState<string>(ALL);
  const [reloadKey, setReloadKey] = useState(0);

  const [loaded, setLoaded] = useState<Loaded | null>(null);
  const [failed, setFailed] = useState(false);
  const [retrying, setRetrying] = useState(false);
  const [loadingMore, setLoadingMore] = useState(false);
  const [processes, setProcesses] = useState<WorkContainer[]>([]);
  const [uploadOpen, setUploadOpen] = useState(false);
  // Only the latest question's answer is applied, a further page included.
  const requestRef = useRef(0);

  useEffect(() => {
    const timer = setTimeout(() => setQuery(search.trim()), SEARCH_PAUSE_MS);
    return () => clearTimeout(timer);
  }, [search]);

  const ask = useCallback<Ask>(
    (skip) =>
      botSkillsApi.list({
        q: query || undefined,
        source: source === ALL ? undefined : (source as SkillSource),
        processId: processId === ALL ? undefined : processId,
        skip,
      }),
    [query, source, processId],
  );

  useEffect(() => {
    const id = ++requestRef.current;
    ask(0)
      .then((res) => {
        if (id !== requestRef.current) return;
        setLoaded({
          items: res.items,
          total: res.total,
          read: res.items.length,
          filtered: query !== "" || source !== ALL || processId !== ALL,
          answers: ask,
        });
        setFailed(false);
      })
      .catch(() => {
        if (id === requestRef.current) setFailed(true);
      })
      .finally(() => {
        if (id !== requestRef.current) return;
        setLoadingMore(false);
        setRetrying(false);
      });
  }, [ask, query, source, processId, reloadKey]);

  useEffect(() => {
    if (!canViewCoverage) return;
    let stale = false;
    workApi
      .listContainers()
      .then((res) => {
        if (!stale) setProcesses(res.items);
      })
      // No list, no process filter: the skills themselves are still here.
      .catch(() => {});
    return () => {
      stale = true;
    };
  }, [canViewCoverage, reloadKey]);

  async function showMore() {
    if (!loaded) return;
    const id = ++requestRef.current;
    setLoadingMore(true);
    try {
      const res = await ask(loaded.read);
      if (id !== requestRef.current) return;
      // A skill changed meanwhile moves to the top and pushes a row that is
      // already here onto this page.
      const known = new Set(loaded.items.map((s) => s.id));
      setLoaded({
        ...loaded,
        items: [...loaded.items, ...res.items.filter((s) => !known.has(s.id))],
        // An empty page ends the list, whatever the total says.
        total: res.items.length > 0 ? res.total : loaded.read,
        read: loaded.read + res.items.length,
      });
    } catch (err) {
      if (id === requestRef.current) {
        toast.error(errorText(err, tc("loadFailed")));
      }
    } finally {
      if (id === requestRef.current) setLoadingMore(false);
    }
  }

  async function download(skill: BotSkill) {
    try {
      saveSkillFile(await botSkillsApi.download(skill.id));
    } catch (err) {
      toast.error(errorText(err, tc("loadFailed")));
    }
  }

  const hasFilters = search !== "" || source !== ALL || processId !== ALL;
  const nothingYet = loaded !== null && loaded.items.length === 0 && !loaded.filtered;

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <div className="flex items-center gap-2">
            <h1 className="text-2xl font-semibold" data-testid="bot-skills-heading">
              {t("title")}
            </h1>
            <Hint text={tSections("botSkills.hint")} data-testid="bot-skills-hint-title" />
          </div>
          <p className="text-sm text-muted-foreground">{t("subtitle")}</p>
          {loaded && !failed && !nothingYet && (
            <p className="text-sm text-muted-foreground" data-testid="bot-skills-count">
              {t("count", { count: loaded.total })}
            </p>
          )}
        </div>
        <Button onClick={() => setUploadOpen(true)} data-testid="bot-skills-btn-upload">
          <Upload className="size-4" />
          {t("upload")}
        </Button>
      </div>

      {loaded && (!nothingYet || hasFilters) && (
        <div className="flex flex-wrap items-center gap-3">
          <div className="relative min-w-48 flex-1">
            <Search className="absolute left-2.5 top-1/2 h-4 w-4 -translate-y-1/2 text-muted-foreground" />
            <Input
              data-testid="bot-skills-input-search"
              placeholder={t("searchPlaceholder")}
              aria-label={t("searchPlaceholder")}
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              className="pl-8"
            />
          </div>
          <FilterSelect
            testId="bot-skills-select-source"
            label={t("colSource")}
            value={source}
            onChange={setSource}
            options={[
              { value: ALL, label: t("allSources") },
              { value: "coverage", label: t(SOURCE_LABEL.coverage) },
              { value: "upload", label: t(SOURCE_LABEL.upload) },
            ]}
          />
          {canViewCoverage && processes.length > 0 && (
            <FilterSelect
              testId="bot-skills-select-process"
              label={t("filterProcess")}
              value={processId}
              onChange={setProcessId}
              options={[
                { value: ALL, label: t("allProcesses") },
                ...processes.map((c) => ({ value: c.id, label: c.title })),
              ]}
            />
          )}
          {hasFilters && (
            <Button
              variant="ghost"
              size="sm"
              onClick={() => {
                setSearch("");
                setQuery("");
                setSource(ALL);
                setProcessId(ALL);
              }}
              data-testid="bot-skills-btn-clear-filters"
            >
              <X className="mr-1 h-3 w-3" />
              {tc("clear")}
            </Button>
          )}
        </div>
      )}

      {failed ? (
        <LoadErrorState
          onRetry={() => {
            setRetrying(true);
            setReloadKey((k) => k + 1);
          }}
          retrying={retrying}
          testIdPrefix="bot-skills"
        />
      ) : loaded === null ? (
        <div className="py-12 text-center text-muted-foreground">{tc("loading")}</div>
      ) : nothingYet ? (
        <div
          className="rounded-lg border border-dashed p-10 text-center"
          data-testid="bot-skills-empty"
        >
          <p className="text-lg font-medium">{t("emptyTitle")}</p>
          <p className="mt-1 text-sm text-muted-foreground">{t("emptyText")}</p>
          <div className="mt-5 flex flex-wrap justify-center gap-2">
            {canViewCoverage && (
              <Link
                href="/coverage"
                className={buttonVariants()}
                data-testid="bot-skills-empty-link-coverage"
              >
                {t("goToCoverage")}
              </Link>
            )}
            <Button
              variant="outline"
              onClick={() => setUploadOpen(true)}
              data-testid="bot-skills-empty-btn-upload"
            >
              {t("upload")}
            </Button>
          </div>
        </div>
      ) : loaded.items.length === 0 ? (
        <div
          className="rounded-lg border border-dashed p-12 text-center text-muted-foreground"
          data-testid="bot-skills-empty-filtered"
        >
          {t("emptyFiltered")}
        </div>
      ) : (
        <>
          <div className="rounded-xl border bg-card">
            <Table data-testid="bot-skills-table">
              <TableHeader>
                <TableRow>
                  <TableHead className="px-3">{t("colSkill")}</TableHead>
                  <TableHead>{t("colSource")}</TableHead>
                  <TableHead>{t("colProcess")}</TableHead>
                  <TableHead>{t("colVersion")}</TableHead>
                  <TableHead>{t("colUpdated")}</TableHead>
                  <TableHead className="text-right">{t("colActions")}</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {loaded.items.map((skill) => {
                  const href = `/bot-skills/${skill.id}`;
                  return (
                    <TableRow
                      key={skill.id}
                      data-testid={`bot-skills-row-${skill.id}`}
                      className="cursor-pointer"
                      // For the mouse; the keyboard has the title's link.
                      onClick={(e) => {
                        if ((e.target as Element).closest("a, button")) return;
                        router.push(href);
                      }}
                    >
                      <TableCell className="min-w-56 whitespace-normal px-3 py-3 wrap-anywhere">
                        <Link href={href} className="font-medium hover:underline">
                          {skill.title}
                        </Link>
                        <p className="mt-0.5 text-xs text-muted-foreground">
                          {skill.name}
                        </p>
                      </TableCell>
                      <TableCell>
                        <Badge variant="outline">{t(SOURCE_LABEL[skill.source])}</Badge>
                      </TableCell>
                      <TableCell
                        className="min-w-48 whitespace-normal wrap-anywhere"
                        data-testid={`bot-skills-row-${skill.id}-process`}
                      >
                        <SkillProcess skill={skill} />
                      </TableCell>
                      <TableCell className="tabular-nums">{skill.current_version}</TableCell>
                      <TableCell className="whitespace-nowrap tabular-nums">
                        {formatDate(skill.current_version_at)}
                      </TableCell>
                      <TableCell className="whitespace-nowrap">
                        <div className="flex items-center justify-end gap-1">
                          <Link
                            href={href}
                            className={buttonVariants({ size: "sm", variant: "outline" })}
                            aria-label={t("openAria", { title: skill.title })}
                            data-testid={`bot-skills-row-${skill.id}-btn-open`}
                          >
                            {t("open")}
                          </Link>
                          <Button
                            size="sm"
                            variant="ghost"
                            aria-label={t("downloadAria", { title: skill.title })}
                            onClick={() => void download(skill)}
                            data-testid={`bot-skills-row-${skill.id}-btn-download`}
                          >
                            <Download className="size-4" />
                            {t("download")}
                          </Button>
                        </div>
                      </TableCell>
                    </TableRow>
                  );
                })}
              </TableBody>
            </Table>
          </div>
          {loaded.read < loaded.total && (
            <div className="flex justify-center">
              <Button
                variant="outline"
                disabled={loadingMore || loaded.answers !== ask}
                onClick={() => void showMore()}
                data-testid="bot-skills-btn-more"
              >
                {loadingMore ? tc("loading") : t("showMore")}
              </Button>
            </div>
          )}
        </>
      )}

      {uploadOpen && (
        <UploadSkillDialog
          onClose={() => setUploadOpen(false)}
          onUploaded={(skill) => router.push(`/bot-skills/${skill.id}`)}
        />
      )}
    </div>
  );
}
