"use client";

import { AlertCircle } from "lucide-react";
import { useTranslations } from "next-intl";
import { Button } from "@/components/ui/button";

/** HRP-476: error_code → key pair in the `competences` i18n namespace. The
 *  map owns the code → key relation only; the wording lives in the catalog. */
export const MESSAGE_KEYS: Record<string, { titleKey: string; bodyKey: string }> = {
  parse_error: {
    titleKey: "genErrorParseTitle",
    bodyKey: "genErrorParseBody",
  },
  service_error: {
    titleKey: "genErrorServiceTitle",
    bodyKey: "genErrorServiceBody",
  },
  insufficient_data: {
    titleKey: "genErrorInsufficientDataTitle",
    bodyKey: "genErrorInsufficientDataBody",
  },
  overload: {
    titleKey: "genErrorOverloadTitle",
    bodyKey: "genErrorOverloadBody",
  },
  output_truncated: {
    titleKey: "genErrorTruncatedTitle",
    bodyKey: "genErrorTruncatedBody",
  },
  ai_no_allowed_processor: {
    titleKey: "genErrorNoProviderTitle",
    bodyKey: "genErrorNoProviderBody",
  },
  ai_model_unavailable: {
    titleKey: "genErrorModelUnavailableTitle",
    bodyKey: "genErrorModelUnavailableBody",
  },
  // Either of the two, on sessions from before HRP-1424.
  no_allowed_processor: {
    titleKey: "genErrorNoProcessorTitle",
    bodyKey: "genErrorNoProcessorBody",
  },
};

// Retrying a truncated generation re-runs the same over-budget request; the
// remedy is a narrower scope. Nor does a retry help while the AI settings
// refuse the call: no provider is allowed, or the model is gone with no
// replacement (HRP-987).
const NOT_RETRYABLE = [
  "output_truncated",
  "ai_no_allowed_processor",
  "ai_model_unavailable",
  "no_allowed_processor",
];

export interface ErrorScreenProps {
  errorCode: string | null;
  errorMessage: string | null;
  onRetry?: () => void;
  retrying?: boolean;
}

export function ErrorScreen({
  errorCode,
  errorMessage,
  onRetry,
  retrying = false,
}: ErrorScreenProps) {
  const t = useTranslations("competences");
  const tc = useTranslations("common");
  const keys = errorCode ? MESSAGE_KEYS[errorCode] : undefined;
  const m = keys
    ? { title: t(keys.titleKey), body: t(keys.bodyKey) }
    : {
        title: t("genErrorFallbackTitle"),
        body: errorMessage || t("genErrorFallbackBody"),
      };
  const retryable = !errorCode || !NOT_RETRYABLE.includes(errorCode);
  return (
    <div
      data-testid="compgen-error-screen"
      className="flex flex-col items-center justify-center gap-4 rounded-md border border-destructive/30 bg-destructive/5 p-6 text-center"
    >
      <AlertCircle className="h-10 w-10 text-destructive" />
      <div className="space-y-1">
        <p className="text-base font-medium text-foreground">{m.title}</p>
        <p className="text-sm text-muted-foreground">{m.body}</p>
      </div>
      {onRetry && retryable && (
        <Button
          data-testid="compgen-error-btn-retry"
          onClick={onRetry}
          disabled={retrying}
        >
          {retrying ? t("genRetrying") : tc("tryAgain")}
        </Button>
      )}
    </div>
  );
}
