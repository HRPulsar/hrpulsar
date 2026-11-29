"use client";

import { useCallback, useEffect, useState } from "react";
import { useParams } from "next/navigation";
import { useTranslations } from "next-intl";
import { API_BASE } from "@/lib/api";
import type { ConsentTokenView } from "@/lib/types";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Loader2, ShieldCheck, ShieldAlert, ShieldOff } from "lucide-react";
import { formatDateTime } from "@/lib/date-format";
import { ALERT_TONE } from "@/lib/badge-tones";

interface SignResult {
  signed_at: string;
  status: string;
}

// Mirror of api.ts ``formatApiError`` — but inlined here because the
// public consent page must not import the auth-aware api client (it would
// kick the user to /login on 401, which is wrong for a public link).
// FastAPI returns a string for HTTPException, an array of
// ``{msg, loc, type}`` for 422 validation errors, or an object for
// custom shapes — render each into a readable line.
function formatDetail(detail: unknown, fallback: string): string {
  if (detail == null || detail === "") return fallback;
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail)) {
    const joined = detail
      .map((entry) => {
        if (entry && typeof entry === "object") {
          const e = entry as { msg?: unknown; loc?: unknown };
          if (typeof e.msg === "string") return e.msg;
        }
        return "";
      })
      .filter(Boolean)
      .join("; ");
    return joined || fallback;
  }
  if (typeof detail === "object") {
    const o = detail as { msg?: unknown; message?: unknown };
    if (typeof o.msg === "string") return o.msg;
    if (typeof o.message === "string") return o.message;
  }
  return fallback;
}

export default function ConsentSignPage() {
  const t = useTranslations("auth");
  const { token } = useParams<{ token: string }>();
  const [view, setView] = useState<ConsentTokenView | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [signing, setSigning] = useState(false);
  const [signed, setSigned] = useState<SignResult | null>(null);
  const [signError, setSignError] = useState<string | null>(null);
  // HRP-979: the candidate can take a signed consent back.
  const [revoked, setRevoked] = useState(false);
  const [confirmWithdraw, setConfirmWithdraw] = useState(false);
  const [withdrawing, setWithdrawing] = useState(false);
  const [withdrawError, setWithdrawError] = useState<string | null>(null);

  // Public endpoints — no Authorization header. Using fetch directly to
  // avoid the api client's auth-on-401 redirect.
  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const res = await fetch(`${API_BASE}/recruitment/consent/${token}`);
      if (!res.ok) {
        const data = await res.json().catch(() => ({}));
        throw new Error(
          formatDetail(data.detail, t("linkUnavailable")),
        );
      }
      const data = (await res.json()) as ConsentTokenView;
      setView(data);
      setRevoked(data.status === "revoked");
      if (data.status === "signed") {
        setSigned({
          signed_at: data.signed_at || new Date().toISOString(),
          status: "signed",
        });
      }
    } catch (err) {
      setError(
        err instanceof Error ? err.message : t("pageLoadFailed"),
      );
    } finally {
      setLoading(false);
    }
  }, [token, t]);

  useEffect(() => {
    void load();
  }, [load]);

  async function handleSign() {
    setSigning(true);
    setSignError(null);
    try {
      const res = await fetch(
        `${API_BASE}/recruitment/consent/${token}/sign`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({}),
        },
      );
      if (!res.ok) {
        const data = await res.json().catch(() => ({}));
        throw new Error(
          formatDetail(data.detail, t("consentSaveFailed")),
        );
      }
      const result = (await res.json()) as SignResult;
      setSigned(result);
    } catch (err) {
      // Don't set the page-level ``error`` — the user already loaded the
      // template successfully, we just want an inline error next to the
      // sign button so they can retry without losing the body text.
      setSignError(err instanceof Error ? err.message : t("genericError"));
    } finally {
      setSigning(false);
    }
  }

  async function handleWithdraw() {
    setWithdrawing(true);
    setWithdrawError(null);
    try {
      const res = await fetch(
        `${API_BASE}/recruitment/consent/${token}/revoke`,
        { method: "POST" },
      );
      if (!res.ok) {
        const data = await res.json().catch(() => ({}));
        throw new Error(
          formatDetail(data.detail, t("consentWithdrawFailed")),
        );
      }
      setRevoked(true);
    } catch (err) {
      setWithdrawError(
        err instanceof Error ? err.message : t("consentWithdrawFailed"),
      );
    } finally {
      setWithdrawing(false);
    }
  }

  if (loading) {
    return (
      <div className="flex items-center justify-center py-16 text-sm text-muted-foreground">
        <Loader2 className="mr-2 size-4 animate-spin" />
        {t("loadingEllipsis")}
      </div>
    );
  }

  if (error || !view) {
    return (
      <div
        data-testid="consent-page-error"
        className="rounded-lg border border-dashed p-12 text-center text-sm"
      >
        <ShieldAlert className="mx-auto mb-3 size-10 text-amber-500" />
        <p className="text-base font-medium">{t("linkUnavailable")}</p>
        <p className="mt-2 text-muted-foreground">
          {error || t("linkExpiredOrInvalid")}
        </p>
      </div>
    );
  }

  if (revoked) {
    return (
      <div
        data-testid="consent-page-revoked"
        className="rounded-lg border p-12 text-center text-sm"
      >
        <ShieldOff className="mx-auto mb-3 size-10 text-muted-foreground" />
        <p className="text-base font-medium">{t("consentWithdrawn")}</p>
        <p className="mt-2 text-muted-foreground">
          {t("consentWithdrawnBody")}
        </p>
      </div>
    );
  }

  if (signed) {
    return (
      <div className="space-y-4">
        <div
          data-testid="consent-page-signed"
          className={`rounded-lg border p-12 text-center text-sm ${ALERT_TONE.emerald}`}
        >
          <ShieldCheck className="mx-auto mb-3 size-10 text-emerald-600 dark:text-emerald-400" />
          <p className="text-base font-medium">{t("consentRecorded")}</p>
          <p className="mt-2">
            {t("signedOn", { date: formatDateTime(signed.signed_at) })}
          </p>
        </div>
        <div className="space-y-2 rounded-md border bg-card p-3">
          {withdrawError && (
            <div
              data-testid="consent-page-withdraw-error"
              role="alert"
              className={`rounded-md border p-2 text-xs ${ALERT_TONE.rose}`}
            >
              {withdrawError}
            </div>
          )}
          {confirmWithdraw ? (
            <div className="flex flex-wrap items-center justify-between gap-3">
              <p className="text-xs text-muted-foreground">
                {t("consentWithdrawPrompt")}
              </p>
              <div className="flex gap-2">
                <Button
                  variant="outline"
                  size="sm"
                  onClick={() => setConfirmWithdraw(false)}
                  disabled={withdrawing}
                  data-testid="consent-page-withdraw-cancel-btn"
                >
                  {t("consentWithdrawKeep")}
                </Button>
                <Button
                  variant="destructive"
                  size="sm"
                  onClick={() => void handleWithdraw()}
                  disabled={withdrawing}
                  data-testid="consent-page-withdraw-confirm-btn"
                >
                  {withdrawing && <Loader2 className="size-4 animate-spin" />}
                  {t("consentWithdrawConfirm")}
                </Button>
              </div>
            </div>
          ) : (
            <div className="flex flex-wrap items-center justify-between gap-3">
              <p className="text-xs text-muted-foreground">
                {t("consentWithdrawHint")}
              </p>
              <Button
                variant="outline"
                size="sm"
                onClick={() => setConfirmWithdraw(true)}
                data-testid="consent-page-btn-withdraw"
              >
                <ShieldOff className="size-4" />
                {t("consentWithdrawBtn")}
              </Button>
            </div>
          )}
        </div>
      </div>
    );
  }

  const isExpired = view.status === "expired";
  // HRP-1133: a newer link replaced this one (a corrected address or a new
  // consent text); the newest letter carries the link to sign.
  const isSuperseded = view.status === "superseded";

  return (
    <div data-testid="consent-page" className="space-y-4">
      <header className="space-y-1">
        <h1 className="text-2xl font-semibold tracking-tight">
          {t("consentPageTitle")}
        </h1>
        <p className="text-sm text-muted-foreground">
          {t("candidateLabel", {
            name: view.candidate_name || t("unnamedCandidate"),
          })}
        </p>
      </header>

      <Card>
        <CardHeader>
          <CardTitle className="text-base">{view.template_name}</CardTitle>
        </CardHeader>
        <CardContent>
          <div
            className="prose prose-sm max-w-none whitespace-pre-wrap text-sm leading-relaxed"
            data-testid="consent-page-body"
          >
            {view.template_body}
          </div>
        </CardContent>
      </Card>

      {isExpired || isSuperseded ? (
        <div
          data-testid="consent-page-link-closed"
          className={`rounded-md border p-3 text-xs ${ALERT_TONE.amber}`}
        >
          {isSuperseded ? t("consentLinkSuperseded") : t("consentLinkExpired")}
        </div>
      ) : (
        <div className="space-y-2">
          {signError && (
            <div
              data-testid="consent-page-sign-error"
              role="alert"
              className={`rounded-md border p-2 text-xs ${ALERT_TONE.rose}`}
            >
              {signError}
            </div>
          )}
          <div className="flex items-center justify-between gap-3 rounded-md border bg-card p-3">
            <p className="text-xs text-muted-foreground">
              {t("consentDisclaimer")}
            </p>
            <Button
              onClick={handleSign}
              disabled={signing}
              data-testid="consent-page-btn-sign"
            >
              {signing ? (
                <Loader2 className="size-4 animate-spin" />
              ) : (
                <ShieldCheck className="size-4" />
              )}
              {t("signConsent")}
            </Button>
          </div>
        </div>
      )}
    </div>
  );
}
