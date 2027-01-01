"use client";

import { useRef } from "react";
import { useTranslations } from "next-intl";
import { Copy } from "lucide-react";
import { toast } from "sonner";

import { Button } from "@/components/ui/button";
import { copyText } from "@/lib/copy-text";

/** A text to take away, with its Copy button. */
export function CopyBox({
  text,
  label,
  testId,
  autoFocus,
}: {
  text: string;
  /** What is copied, for a screen reader: a page has several. */
  label: string;
  testId: string;
  autoFocus?: boolean;
}) {
  const t = useTranslations("apiKeys");
  const shown = useRef<HTMLPreElement>(null);

  async function copy() {
    if (await copyText(text, shown.current)) toast.success(t("copied"));
    else toast.error(t("copyFailed"));
  }

  return (
    <div className="flex flex-wrap items-start gap-2">
      <pre
        ref={shown}
        className="min-w-0 flex-1 basis-56 rounded-md border bg-muted px-3 py-2 font-mono text-xs whitespace-pre-wrap break-all"
        data-testid={testId}
      >
        {text}
      </pre>
      <Button
        size="sm"
        variant="outline"
        autoFocus={autoFocus}
        aria-label={t("copyAria", { what: label })}
        onClick={() => void copy()}
        data-testid={`${testId}-btn-copy`}
      >
        <Copy className="size-4" />
        {t("copy")}
      </Button>
    </div>
  );
}
