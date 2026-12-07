// HRP-1281: the subject areas are a fixed list the backend validates
// (app/modules/company/subject_areas.py) - the same keys, in the same order
// the pickers list them, each with a label in the catalog.
import { describe, expect, it } from "vitest";

import enMessages from "../../messages/en.json";
import { mainSubjectArea, SUBJECT_AREAS } from "@/lib/subject-areas";

// Copied from the backend's ``SubjectArea``: a key added on one side only
// fails here.
const BACKEND_KEYS = [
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
];

describe("subject areas", () => {
  it("lists the backend's keys in its order", () => {
    expect([...SUBJECT_AREAS]).toEqual(BACKEND_KEYS);
  });

  it("has a label for every key, in the list's order", () => {
    expect(Object.keys(enMessages.subjectArea)).toEqual(BACKEND_KEYS);
  });
});

describe("mainSubjectArea", () => {
  const step = (
    position: number,
    subject_area: (typeof BACKEND_KEYS)[number] | null,
    hours_per_year: number | null,
  ) => ({ position, subject_area, hours_per_year }) as Parameters<
    typeof mainSubjectArea
  >[0][number];

  it("is the area with the most hours", () => {
    expect(
      mainSubjectArea([
        step(1, "legal", 2),
        step(2, "sales", 10),
        step(3, "legal", 2),
        step(4, "legal", 2),
      ]),
    ).toBe("sales");
  });

  it("counts steps when no step with an area has hours", () => {
    expect(
      mainSubjectArea([
        step(1, "sales", null),
        step(2, "legal", null),
        step(3, "legal", 0),
        step(4, null, 40),
      ]),
    ).toBe("legal");
  });

  it("settles a tie by the earlier step", () => {
    expect(
      mainSubjectArea([step(2, "legal", 5), step(1, "sales", 5)]),
    ).toBe("sales");
  });

  it("is none when no step has an area", () => {
    expect(mainSubjectArea([step(1, null, 10)])).toBeNull();
    expect(mainSubjectArea([])).toBeNull();
  });
});
