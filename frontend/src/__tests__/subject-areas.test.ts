// HRP-1281: the subject areas are a fixed list the backend validates
// (app/modules/company/subject_areas.py) - the same keys, in the same order
// the pickers list them, each with a label in the catalog.
import { describe, expect, it } from "vitest";

import enMessages from "../../messages/en.json";
import {
  areaAfterParentChange,
  inheritedSubjectArea,
  mainSubjectArea,
  SUBJECT_AREAS,
  type SubjectArea,
} from "@/lib/subject-areas";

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

describe("inheritedSubjectArea", () => {
  const division = (
    id: string,
    parent_id: string | null,
    subject_area: SubjectArea | null,
  ) => ({ id, parent_id, subject_area });
  const tree = [
    division("sales", null, "sales"),
    division("sales-eu", "sales", null),
    division("sales-eu-north", "sales-eu", null),
    division("sales-legal", "sales", "legal"),
    division("office", null, null),
    division("office-desk", "office", null),
  ];

  it("is the division's own area", () => {
    expect(inheritedSubjectArea(tree, "sales")).toBe("sales");
    expect(inheritedSubjectArea(tree, "sales-legal")).toBe("legal");
  });

  it("climbs to the nearest ancestor that has one", () => {
    expect(inheritedSubjectArea(tree, "sales-eu")).toBe("sales");
    expect(inheritedSubjectArea(tree, "sales-eu-north")).toBe("sales");
  });

  it("is none when nothing up the branch has an area", () => {
    expect(inheritedSubjectArea(tree, "office-desk")).toBeNull();
  });

  it("is none for the top level and for a division outside the list", () => {
    expect(inheritedSubjectArea(tree, "")).toBeNull();
    expect(inheritedSubjectArea(tree, null)).toBeNull();
    expect(inheritedSubjectArea(tree, "gone")).toBeNull();
    expect(
      inheritedSubjectArea([division("orphan", "gone", null)], "orphan"),
    ).toBeNull();
  });

  it("ends a parent cycle without an area", () => {
    const loop = [division("a", "b", null), division("b", "a", null)];
    expect(inheritedSubjectArea(loop, "a")).toBeNull();
  });
});

describe("areaAfterParentChange", () => {
  const auto = (value: SubjectArea | "") => ({ value, auto: true });
  const picked = (value: SubjectArea | "") => ({ value, auto: false });

  it("puts the new parent's area in, over a hand pick too", () => {
    expect(areaAfterParentChange(picked(""), "legal", "")).toEqual(auto("legal"));
    expect(areaAfterParentChange(auto("sales"), "legal", "")).toEqual(auto("legal"));
    expect(areaAfterParentChange(picked("finance"), "legal", "hr")).toEqual(
      auto("legal"),
    );
  });

  it("takes back what the form put in when the new parent has no area", () => {
    // Create under Sales, then a parent with no area up its branch: none.
    expect(areaAfterParentChange(auto("sales"), null, "")).toEqual(picked(""));
    // Editing: the saved area comes back, not the one the form had put in.
    expect(areaAfterParentChange(auto("legal"), null, "finance")).toEqual(
      picked("finance"),
    );
  });

  it("does the same for the top level, which has no area either", () => {
    expect(areaAfterParentChange(auto("sales"), null, "")).toEqual(picked(""));
    expect(areaAfterParentChange(picked("hr"), null, "")).toEqual(picked("hr"));
  });

  it("leaves a hand pick alone when the new parent has no area", () => {
    expect(areaAfterParentChange(picked("finance"), null, "")).toEqual(
      picked("finance"),
    );
    // "None" picked by hand is a pick like any other.
    expect(areaAfterParentChange(picked(""), null, "sales")).toEqual(picked(""));
  });

  it("gives the saved area back on the way home to the saved parent", () => {
    // Own area finance under Sales: to Legal and back does not leave sales.
    const away = areaAfterParentChange(picked("finance"), "legal", "finance");
    expect(away).toEqual(auto("legal"));
    expect(areaAfterParentChange(away, "sales", "finance", true)).toEqual(
      picked("finance"),
    );
    // No own area (inherits): the same round trip saves no copy of sales.
    const left = areaAfterParentChange(picked(""), "legal", "");
    expect(areaAfterParentChange(left, "sales", "", true)).toEqual(picked(""));
  });

  it("keeps a hand pick on the way home too", () => {
    expect(areaAfterParentChange(picked("hr"), "sales", "finance", true)).toEqual(
      picked("hr"),
    );
  });
});
