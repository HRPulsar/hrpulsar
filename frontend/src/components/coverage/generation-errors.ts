/** HRP-854: `error_code` of a failed decomposition session or step skill →
 * key in the `coverage` catalog. The map owns the code → key relation only;
 * the wording lives in the catalog. */
const ERROR_KEYS: Record<string, string> = {
  credits_limit_reached: "genErrorCredits",
  credits_demo_quota_exhausted: "genErrorDemoQuota",
  // Either of the next two, on rows from before HRP-1424.
  no_allowed_processor: "genErrorNoUsableModel",
  ai_no_allowed_processor: "genErrorNoProcessor",
  ai_model_unavailable: "genErrorModelUnavailable",
  output_truncated: "genErrorTruncated",
  overload: "genErrorOverload",
  insufficient_data: "genErrorInsufficientData",
  parse_error: "genErrorParse",
  wrong_language: "genErrorLanguage",
  reaped_stuck: "genErrorNotFinished",
  work_skill_not_applicable: "genErrorNotAiStep",
  work_skill_pack_unavailable: "genErrorRoleUnavailable",
};

/** The failure line in the reader's locale: a known code renders from the
 * catalog, an unknown one (`service_error` among them) as the surface's
 * generic failure, and a row from before the codes existed falls back to
 * its stored text. */
export function generationErrorText(
  t: (key: string) => string,
  code: string | null,
  message: string | null,
  fallbackKey: string,
): string {
  if (code) {
    const key = ERROR_KEYS[code];
    return key ? t(key) : t(fallbackKey);
  }
  return message ?? t(fallbackKey);
}
