"use client";

// HRP-1322: one search for the whole recruitment path - the vacancy list,
// a vacancy and a candidate page carry the same field. A query shows two
// groups, vacancies and people; a person found by resume or transcript
// text comes with the words around the match and opens the candidate page.

import { useEffect, useId, useRef, useState } from "react";
import Link from "next/link";
import { useTranslations } from "next-intl";
import { Search } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { api } from "@/lib/api";
import type { RecruitmentSearchResult } from "@/lib/recruitment-types";
import {
  VACANCY_STATUS_COLORS,
  vacancyStatusBadgeLabel,
} from "@/lib/vacancy-status";

// Mirror `search_service.MIN_QUERY_LENGTH` / `MAX_QUERY_LENGTH`: the API
// answers 422 outside them, so the field never sends such a query.
const MIN_QUERY_LENGTH = 2;
const MAX_QUERY_LENGTH = 200;
const DEBOUNCE_MS = 300;

// Static keys, so the i18n guards see each of them.
const SOURCE_KEYS: Record<
  RecruitmentSearchResult["people"][number]["source"],
  string
> = {
  name: "searchSourceName",
  resume: "searchSourceResume",
  transcript: "searchSourceTranscript",
};

/** Every occurrence of the query in `text`, marked. The text is split by
 * the query itself, so the marks sit where the matches are whatever case
 * folding does to the length of a string; a space in the query stands for
 * any run of whitespace, as it does on the server. */
function Highlighted({ text, query }: { text: string; query: string }) {
  const pattern = query
    .replace(/[.*+?^${}()|[\]\\]/g, "\\$&")
    .replace(/ /g, "\\s+");
  if (!pattern) return <>{text}</>;
  const parts = text.split(new RegExp(`(${pattern})`, "giu"));
  return (
    <>
      {parts.map((part, index) =>
        index % 2 === 1 ? (
          <mark
            key={index}
            className="rounded bg-amber-100 px-0.5 text-inherit dark:bg-amber-900/50"
          >
            {part}
          </mark>
        ) : (
          part
        ),
      )}
    </>
  );
}

export function RecruitmentSearch() {
  const t = useTranslations("recruitment");
  const [input, setInput] = useState("");
  // The results lie over the page. Escape, a click elsewhere and focus
  // leaving the search put them away and keep the query; the field brings
  // them back.
  const [open, setOpen] = useState(false);
  const root = useRef<HTMLDivElement>(null);
  const field = useRef<HTMLInputElement>(null);
  // Escape from a result returns focus to the field, and that one focus
  // must not reopen what Escape has just closed.
  const keepClosed = useRef(false);
  const panelId = useId();
  // The answer remembers the query it is for: an answer to an older query
  // is simply not the current one, so nothing stale is ever shown.
  const [answer, setAnswer] = useState<{
    query: string;
    result: RecruitmentSearchResult | null;
  } | null>(null);
  // Bumped by "Try again": the same query is asked once more.
  const [attempt, setAttempt] = useState(0);

  // The server collapses whitespace the same way before matching.
  const query = input.trim().split(/\s+/).join(" ");
  const searching = query.length >= MIN_QUERY_LENGTH;

  useEffect(() => {
    if (!searching) return;
    let cancelled = false;
    const timer = setTimeout(() => {
      api
        .get<RecruitmentSearchResult>(
          `/recruitment/search?q=${encodeURIComponent(query)}`,
        )
        .then((result) => {
          if (!cancelled) setAnswer({ query, result });
        })
        .catch(() => {
          if (!cancelled) setAnswer({ query, result: null });
        });
    }, DEBOUNCE_MS);
    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
  }, [query, searching, attempt]);

  useEffect(() => {
    if (!open) return;
    const onDown = (event: MouseEvent) => {
      if (!root.current?.contains(event.target as Node)) setOpen(false);
    };
    document.addEventListener("mousedown", onDown);
    return () => document.removeEventListener("mousedown", onDown);
  }, [open]);

  const current = searching && answer?.query === query ? answer : null;
  const shown = open && query.length > 0;
  const result = current?.result ?? null;
  const truncated = !!result && (result.vacancies_truncated || result.people_truncated);
  // "20+" when the server cut the group at its limit.
  const count = (n: number, cut: boolean) => (cut ? `${n}+` : String(n));
  // What a screen reader hears as the results change under the field.
  const announcement = !shown
    ? ""
    : !searching
      ? t("searchMinLength", { count: MIN_QUERY_LENGTH })
      : !current
        ? t("searchLoading")
        : !result
          ? t("searchFailed")
          : t("searchSummary", {
              vacancies: count(result.vacancies.length, result.vacancies_truncated),
              people: count(result.people.length, result.people_truncated),
            });

  return (
    <div
      className="relative"
      ref={root}
      data-testid="recruitment-search"
      onKeyDown={(e) => {
        if (e.key !== "Escape") return;
        // A search field clears itself on Escape by default; here Escape
        // only puts the results away, and never takes the query.
        e.preventDefault();
        if (!open) return;
        setOpen(false);
        if (document.activeElement !== field.current) {
          keepClosed.current = true;
          field.current?.focus();
        }
      }}
      onBlur={(e) => {
        if (!root.current?.contains(e.relatedTarget as Node | null)) {
          setOpen(false);
        }
      }}
    >
      <Search className="pointer-events-none absolute left-2.5 top-2.5 h-4 w-4 text-muted-foreground" />
      <Input
        ref={field}
        type="search"
        role="combobox"
        aria-expanded={shown}
        aria-controls={panelId}
        aria-haspopup="dialog"
        value={input}
        maxLength={MAX_QUERY_LENGTH}
        onChange={(e) => {
          setInput(e.target.value);
          setOpen(true);
        }}
        onFocus={() => {
          if (keepClosed.current) keepClosed.current = false;
          else setOpen(true);
        }}
        onClick={() => setOpen(true)}
        placeholder={t("searchPlaceholder")}
        aria-label={t("searchLabel")}
        title={t("searchLabel")}
        className="pl-8"
        autoComplete="off"
        data-testid="recruitment-search-input"
      />
      <p
        className="sr-only"
        role="status"
        aria-live="polite"
        data-testid="recruitment-search-status"
      >
        {announcement}
      </p>
      {shown && (
        <div
          id={panelId}
          role="dialog"
          aria-label={t("searchLabel")}
          className="absolute inset-x-0 top-full z-30 mt-1 max-h-[70vh] space-y-4 overflow-y-auto rounded-md border bg-popover p-3 text-sm text-popover-foreground shadow-md outline-none"
          // A press on a result must not take focus from the field: the
          // panel would close on that blur before the click lands. Anywhere
          // else the press is left alone, so a snippet can be selected - the
          // panel takes the focus then (tabIndex) and stays open.
          tabIndex={-1}
          onMouseDown={(e) => {
            if ((e.target as Element).closest("a, button")) e.preventDefault();
          }}
          data-testid="recruitment-search-results"
        >
          {!searching ? (
            <p className="text-muted-foreground">
              {t("searchMinLength", { count: MIN_QUERY_LENGTH })}
            </p>
          ) : !current ? (
            <p className="text-muted-foreground">{t("searchLoading")}</p>
          ) : !result ? (
            <div
              className="flex flex-wrap items-center gap-3"
              data-testid="recruitment-search-failed"
            >
              <p className="text-destructive">{t("searchFailed")}</p>
              <Button
                size="sm"
                variant="outline"
                onClick={() => {
                  setAnswer(null);
                  setAttempt((n) => n + 1);
                }}
                data-testid="recruitment-search-retry"
              >
                {t("searchRetry")}
              </Button>
            </div>
          ) : (
            <>
              {truncated && (
                <p
                  className="text-xs text-muted-foreground"
                  data-testid="recruitment-search-truncated"
                >
                  {t("searchTruncated")}
                </p>
              )}
              <section data-testid="recruitment-search-vacancies">
                <h3 className="mb-1 font-medium">
                  {t("searchGroupVacancies", {
                    count: count(
                      result.vacancies.length,
                      result.vacancies_truncated,
                    ),
                  })}
                </h3>
                {result.vacancies.length === 0 ? (
                  <p className="text-muted-foreground">
                    {t("searchNoVacancies")}
                  </p>
                ) : (
                  <ul className="divide-y">
                    {result.vacancies.map((vacancy) => (
                      <li
                        key={vacancy.id}
                        className="py-2"
                        data-testid={`recruitment-search-vacancy-${vacancy.id}`}
                      >
                        <div className="flex flex-wrap items-center gap-2">
                          <Link
                            href={`/recruitment/requisitions/${vacancy.id}`}
                            onClick={() => setOpen(false)}
                            className="font-medium hover:underline"
                          >
                            <Highlighted text={vacancy.title} query={query} />
                          </Link>
                          <Badge
                            variant="secondary"
                            className={VACANCY_STATUS_COLORS[vacancy.status] || ""}
                          >
                            {vacancyStatusBadgeLabel(t, vacancy.status)}
                          </Badge>
                        </div>
                        {(vacancy.position_title || vacancy.division_name) && (
                          <p className="text-xs text-muted-foreground">
                            <Highlighted
                              text={[vacancy.position_title, vacancy.division_name]
                                .filter(Boolean)
                                .join(" / ")}
                              query={query}
                            />
                          </p>
                        )}
                      </li>
                    ))}
                  </ul>
                )}
              </section>
              <section data-testid="recruitment-search-people">
                <h3 className="mb-1 font-medium">
                  {t("searchGroupPeople", {
                    count: count(result.people.length, result.people_truncated),
                  })}
                </h3>
                {result.people.length === 0 ? (
                  <p className="text-muted-foreground">{t("searchNoPeople")}</p>
                ) : (
                  <ul className="divide-y">
                    {result.people.map((person) => (
                      <li
                        key={person.candidate_id}
                        className="py-2"
                        data-testid={`recruitment-search-person-${person.candidate_id}`}
                      >
                        <div className="flex flex-wrap items-center gap-2">
                          <Link
                            href={
                              person.vacancy_id
                                ? `/recruitment/candidates/${person.candidate_id}?vacancyId=${person.vacancy_id}`
                                : `/recruitment/candidates/${person.candidate_id}`
                            }
                            onClick={() => setOpen(false)}
                            className="font-medium hover:underline"
                          >
                            <Highlighted
                              text={person.candidate_name}
                              query={query}
                            />
                          </Link>
                          <Badge variant="outline">
                            {t(SOURCE_KEYS[person.source])}
                          </Badge>
                        </div>
                        {person.vacancy_title && (
                          <p className="text-xs text-muted-foreground">
                            {person.vacancy_title}
                          </p>
                        )}
                        {person.snippet && (
                          <p
                            className="mt-1 text-xs"
                            data-testid={`recruitment-search-person-${person.candidate_id}-snippet`}
                          >
                            <Highlighted text={person.snippet} query={query} />
                          </p>
                        )}
                      </li>
                    ))}
                  </ul>
                )}
              </section>
            </>
          )}
        </div>
      )}
    </div>
  );
}
