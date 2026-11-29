// HRP-1132: an employment spell's length comes from the API as numbers
// (`compute_duration`, HRP-151 buckets) and is worded here in the reader's
// language - it used to arrive as an English string on every locale.

export interface EmploymentDuration {
  years: number;
  months: number;
  days: number;
}

type Translate = (key: string, values: { count: number }) => string;

/** "2 years 2 months", "2 Jahre 2 Monate" - the non-zero units in order,
 *  each through `employees.duration{Years,Months,Days}`. */
export function formatEmploymentDuration(t: Translate, d: EmploymentDuration): string {
  const parts: [string, number][] = [
    ["durationYears", d.years],
    ["durationMonths", d.months],
    ["durationDays", d.days],
  ];
  return parts
    .filter(([, count]) => count > 0)
    .map(([key, count]) => t(key, { count }))
    .join(" ");
}
