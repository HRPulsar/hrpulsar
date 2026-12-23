import { useTranslations } from "next-intl";

/**
 * HRP-1281: the business functions a division or a process step belongs to -
 * the backend's fixed list (`app/modules/company/subject_areas.py`), in its
 * order. A step is offered only people whose division has the step's area.
 */
export const SUBJECT_AREAS = [
  "sales",
  "business_development",
  "marketing",
  "customer_support",
  "consulting",
  "software_development",
  "it_infrastructure",
  "information_security",
  "data_analytics",
  "product_management",
  "project_management",
  "design",
  "finance",
  "legal",
  "hr",
  "procurement",
  "logistics",
  "manufacturing",
  "operations",
  "engineering_rnd",
  "quality",
  "education",
  "healthcare",
  "administration",
  "management",
] as const;

export type SubjectArea = (typeof SUBJECT_AREAS)[number];

export function useSubjectAreaLabel(): (key: SubjectArea) => string {
  const t = useTranslations("subjectArea");
  return (key) => t(key);
}

/**
 * HRP-1281: the process's main subject area for its header - the one with
 * the most yearly hours, or with the most steps when no step that has an
 * area is estimated; a tie goes to the area that comes first in the process.
 * Not stored: it follows the steps.
 */
export function mainSubjectArea(
  steps: readonly {
    subject_area?: SubjectArea | null;
    hours_per_year?: number | null;
    position: number;
  }[],
): SubjectArea | null {
  const tagged = steps.filter((s) => s.subject_area);
  const byHours = tagged.some((s) => (s.hours_per_year ?? 0) > 0);
  const weights = new Map<SubjectArea, { total: number; first: number }>();
  for (const s of tagged) {
    const area = s.subject_area as SubjectArea;
    const w = weights.get(area) ?? { total: 0, first: s.position };
    w.total += byHours ? (s.hours_per_year ?? 0) : 1;
    w.first = Math.min(w.first, s.position);
    weights.set(area, w);
  }
  const [main] = [...weights].sort(
    ([, a], [, b]) => b.total - a.total || a.first - b.first,
  );
  return main ? main[0] : null;
}

/**
 * HRP-1281: the area a division works under - its own, else its nearest
 * ancestor's, as `effective_areas` resolves it on the backend. A parent
 * cycle or a parent outside the list ends the walk without an area.
 */
export function inheritedSubjectArea(
  divisions: readonly {
    id: string;
    parent_id: string | null;
    subject_area: SubjectArea | null;
  }[],
  id: string | null | undefined,
): SubjectArea | null {
  const byId = new Map(divisions.map((d) => [d.id, d]));
  const seen = new Set<string>();
  let node = id ? byId.get(id) : undefined;
  while (node && !seen.has(node.id)) {
    if (node.subject_area) return node.subject_area;
    seen.add(node.id);
    node = node.parent_id ? byId.get(node.parent_id) : undefined;
  }
  return null;
}

/** HRP-1281: the area field of a division window - what it shows, and whether
 *  the form put that value there (`auto`) or a person picked it. */
export interface AreaField {
  value: SubjectArea | "";
  auto: boolean;
}

/**
 * HRP-1281: the area field after the parent select changed.
 *
 * A parent with an area - its own or an inherited one - puts it in the field,
 * over a hand pick too. A parent without one, the top level and, when
 * editing, the parent the division is saved under bring nothing: the field
 * gives back what the form had put there and shows the division's own area
 * again (`own` - none for a new division, the saved one for an existing), so
 * an area nobody chose is never saved. A hand pick stays.
 */
export function areaAfterParentChange(
  field: AreaField,
  parentArea: SubjectArea | null,
  own: SubjectArea | "",
  backToSavedParent = false,
): AreaField {
  if (parentArea && !backToSavedParent) return { value: parentArea, auto: true };
  return field.auto ? { value: own, auto: false } : field;
}
