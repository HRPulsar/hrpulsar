// HRP-1398: the process a part of the Coverage page is drawn for, in the
// tests that mount one part without the page. A reader's process by default:
// a test turns on what its case is about. Not a test: vitest collects
// `*.test.ts(x)`.

import { type ReactNode, useEffect } from "react";

import { type Process, ProcessProvider, useStepChanges } from "@/components/coverage/process-context";

type Facts = Omit<Process, "changes">;

/** `children` on the page of that process. `rows` are the coverage rows drawn:
 * other ones stand for the coverage read again, as on the page. */
export function InProcess({ children, rows, ...over }: Partial<Facts> & { children: ReactNode; rows?: unknown }) {
  const changes = useStepChanges();
  const { rowsRead } = changes;
  useEffect(() => rowsRead(), [rows, rowsRead]);
  const facts: Facts = {
    containerId: "c-1",
    canEdit: false,
    canOpenHireNeed: false,
    canRegisterAgent: false,
    archived: false,
    reload: () => {},
    stepsSaved: () => {},
    ...over,
  };
  return <ProcessProvider value={{ ...facts, changes }}>{children}</ProcessProvider>;
}
