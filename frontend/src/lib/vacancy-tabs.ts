// HRP-1322: the tabs of a vacancy page in their order, and the tab a `?tab=`
// value opens. The vacancy opens on its people; Overview, the vacancy card,
// stands first in the row. Each tab carries its testid whole, so the testid
// check sees it, and its label, a key of the `recruitment` catalog (the
// `*KEY*` name puts the labels under the i18n key guard).
export const VACANCY_TAB_KEYS = [
  { value: "overview", testId: "recruitment-vacancy-tab-overview", labelKey: "vacancyTabOverview" },
  { value: "candidates", testId: "recruitment-vacancy-tab-candidates", labelKey: "candidatesTitle" },
  { value: "questions", testId: "recruitment-vacancy-tab-questions", labelKey: "vacancyTabQuestions" },
  { value: "assessments", testId: "recruitment-vacancy-tab-assessments", labelKey: "vacancyTabAssessments" },
  { value: "reports", testId: "recruitment-vacancy-tab-reports", labelKey: "breadcrumbReports" },
  { value: "analytics", testId: "recruitment-vacancy-tab-analytics", labelKey: "vacancyTabAnalytics" },
] as const;
export type VacancyTab = (typeof VACANCY_TAB_KEYS)[number]["value"];

/** The tab with no `?tab=` in the address. */
export const DEFAULT_VACANCY_TAB: VacancyTab = "candidates";

export function tabFromParam(param: string | null): VacancyTab {
  // HRP-180: the old Profile tab is on Overview now.
  if (param === "profile") return "overview";
  return VACANCY_TAB_KEYS.find((tab) => tab.value === param)?.value ?? DEFAULT_VACANCY_TAB;
}
