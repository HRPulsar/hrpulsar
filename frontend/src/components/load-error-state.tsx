"use client";

import { useTranslations } from "next-intl";

import { Button } from "@/components/ui/button";

// HRP-728: an API failure on a list page must render as an error with a
// retry, not as the empty state ("no records yet") the lists used to fall
// back to. One block for every list; the page supplies its testid prefix.
export function LoadErrorState({
  onRetry,
  retrying = false,
  testIdPrefix,
  staleText,
  // Pages whose ids predate the `<prefix>-load-failed` shape keep them.
  failedTestId = `${testIdPrefix}-load-failed`,
  retryTestId = `${testIdPrefix}-load-retry`,
}: {
  onRetry: () => void;
  retrying?: boolean;
  testIdPrefix: string;
  /** HRP-1417: what was read before is still shown - a line over it that says
   * so, not a block in its place. */
  staleText?: string;
  failedTestId?: string;
  retryTestId?: string;
}) {
  const tc = useTranslations("common");
  return (
    <div
      role={staleText ? "alert" : undefined}
      className={
        staleText
          ? "sticky top-0 z-10 mb-2 flex items-center justify-between gap-3 rounded-md border bg-card px-4 py-2"
          : "flex flex-col items-center justify-center gap-3 py-12"
      }
      data-testid={failedTestId}
    >
      <p className="text-sm text-muted-foreground">{staleText ?? tc("loadFailed")}</p>
      <Button
        size="sm"
        variant="outline"
        data-testid={retryTestId}
        disabled={retrying}
        onClick={onRetry}
      >
        {tc("tryAgain")}
      </Button>
    </div>
  );
}
