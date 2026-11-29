"use client";

import { use, useCallback, useEffect, useRef, useState } from "react";
import { useTranslations } from "next-intl";
import { api } from "@/lib/api";
import { usePermissions } from "@/hooks/use-permissions";
import {
  Card,
  CardContent,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { AlertTriangle, Download, Loader2, ShieldOff } from "lucide-react";
import { toast } from "sonner";
import { RecruitmentBreadcrumbs } from "@/components/recruitment";
import { formatDate, formatDateTime } from "@/lib/date-format";
import { ALERT_TONE } from "@/lib/badge-tones";
import { processingStatusLabel } from "@/lib/recruitment-types";

type ExportRequest = {
  id: string;
  subject_type: string;
  subject_id: string;
  status: string;
  file_url: string | null;
  expires_at: string | null;
  requested_by: string | null;
  error: string | null;
  created_at: string;
};

const EXPORT_POLL_MS = 3000;

export default function CandidateGDPRPage({
  params,
}: {
  params: Promise<{ id: string }>;
}) {
  const { id } = use(params);
  const t = useTranslations("recruitment");
  const [requests, setRequests] = useState<ExportRequest[]>([]);
  const [loading, setLoading] = useState(true);
  const [exporting, setExporting] = useState(false);
  const [erasing, setErasing] = useState(false);
  // HRP-830: GDPR export and erasure stay the admin and hr roles' whatever
  // the matrix says (`require_role("admin", "hr")`).
  const { isAdmin, isHr } = usePermissions();
  const canComply = isAdmin || isHr;

  // Only the newest read may write the list: a poll sent before "Start
  // export" must not overwrite the request that click just created.
  const latestLoad = useRef(0);
  // ``silent`` is the poll below: it never raises the spinner, and a failed
  // tick (a 502 while the backend restarts) keeps the list on screen, so the
  // processing row - and with it the poll - survives until the next tick.
  const load = useCallback(async (silent = false) => {
    const seq = ++latestLoad.current;
    if (!silent) setLoading(true);
    try {
      const data = await api.get<{ items: ExportRequest[]; total: number }>(
        `/recruitment/gdpr-requests?candidate_id=${id}`,
      );
      if (seq === latestLoad.current) setRequests(data.items);
    } catch {
      if (!silent && seq === latestLoad.current) setRequests([]);
    } finally {
      if (!silent) setLoading(false);
    }
  }, [id]);

  useEffect(() => {
    void load();
  }, [load]);

  // HRP-989 REDO: the export runs in the background, so a request stayed
  // "Processing" until F5. Poll while one is in flight and stop as soon as
  // none is - the vacancy candidates table's pattern (HRP-493).
  const exportInFlight = requests.some(
    (r) => r.status === "pending" || r.status === "processing",
  );
  useEffect(() => {
    if (!exportInFlight) return;
    const timer = setInterval(() => {
      // Nobody is watching a hidden tab; don't keep the backend busy.
      if (document.visibilityState === "visible") void load(true);
    }, EXPORT_POLL_MS);
    return () => clearInterval(timer);
  }, [exportInFlight, load]);

  async function handleExport() {
    setExporting(true);
    try {
      const result = await api.post<ExportRequest>(
        "/recruitment/gdpr-export",
        { candidate_id: id },
      );
      if (result.file_url) {
        window.open(result.file_url, "_blank");
      } else {
        toast.success(
          t("gdprToastExportRegistered", { id: result.id.slice(0, 8) }),
        );
      }
      void load();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : t("gdprExportFailed"));
    } finally {
      setExporting(false);
    }
  }

  async function handleErase() {
    if (!confirm(t("gdprEraseConfirm"))) return;
    if (!confirm(t("gdprEraseConfirmAgain"))) return;
    setErasing(true);
    try {
      await api.post("/recruitment/gdpr-erase", {
        candidate_id: id,
        confirm: true,
      });
      toast.success(t("gdprToastErased"));
      void load();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : t("toastGenericError"));
    } finally {
      setErasing(false);
    }
  }

  return (
    <div className="space-y-5" data-testid="candidate-gdpr-page">
      <RecruitmentBreadcrumbs
        segments={[
          { label: t("candidatesTitle"), href: "/recruitment/candidates" },
          {
            label: t("gdprBreadcrumbProfile"),
            href: `/recruitment/candidates/${id}`,
          },
          { label: t("gdprTitle") },
        ]}
      />
      <header>
        <h1 className="text-xl font-semibold tracking-tight">
          {t("gdprTitle")}
        </h1>
        <p className="mt-1 text-sm text-muted-foreground">
          {t("gdprDescription")}
        </p>
      </header>

      <div className="grid gap-3 sm:grid-cols-2">
        <Card>
          <CardHeader className="pb-2">
            <CardTitle className="flex items-center gap-2 text-sm">
              <Download className="size-4" />
              {t("gdprExportCardTitle")}
            </CardTitle>
          </CardHeader>
          <CardContent className="space-y-3">
            <p className="text-xs text-muted-foreground">
              {t("gdprExportCardBody")}
            </p>
            <Button
              onClick={handleExport}
              disabled={exporting || !canComply}
              data-testid="gdpr-btn-export"
            >
              {exporting ? (
                <Loader2 className="size-4 animate-spin" />
              ) : (
                <Download className="size-4" />
              )}
              {t("gdprExportButton")}
            </Button>
          </CardContent>
        </Card>

        <Card>
          <CardHeader className="pb-2">
            <CardTitle className="flex items-center gap-2 text-sm">
              <ShieldOff className="size-4" />
              {t("gdprEraseCardTitle")}
            </CardTitle>
          </CardHeader>
          <CardContent className="space-y-3">
            <p className="text-xs text-muted-foreground">
              {t("gdprEraseCardBody")}
            </p>
            <div className={`flex gap-2 rounded-md border p-2 text-xs ${ALERT_TONE.amber}`}>
              <AlertTriangle className="size-4 shrink-0" />
              {t("gdprIrreversible")}
            </div>
            <Button
              variant="destructive"
              onClick={handleErase}
              disabled={erasing || !canComply}
              data-testid="gdpr-btn-erase"
            >
              {erasing ? (
                <Loader2 className="size-4 animate-spin" />
              ) : (
                <ShieldOff className="size-4" />
              )}
              {t("gdprEraseButton")}
            </Button>
          </CardContent>
        </Card>
      </div>

      <section className="space-y-2">
        <h2 className="text-sm font-medium">{t("gdprHistoryTitle")}</h2>
        {loading ? (
          <div className="flex items-center justify-center py-8 text-sm text-muted-foreground">
            <Loader2 className="mr-2 size-4 animate-spin" />
            {t("loading")}
          </div>
        ) : requests.length === 0 ? (
          <div className="rounded-md border border-dashed p-6 text-center text-xs text-muted-foreground">
            {t("gdprHistoryEmpty")}
          </div>
        ) : (
          <ul className="space-y-2">
            {requests.map((req) => (
              <li
                key={req.id}
                className="flex items-center justify-between gap-2 rounded-lg border p-3"
                data-testid={`gdpr-request-${req.id}`}
              >
                <div className="flex flex-col gap-0.5">
                  <div className="flex items-center gap-2">
                    <span className="font-mono text-xs">
                      {req.id.slice(0, 8)}
                    </span>
                    <Badge
                      variant={
                        req.status === "completed" ? "default" : "outline"
                      }
                    >
                      {processingStatusLabel(t, req.status)}
                    </Badge>
                    {req.expires_at && (
                      <span className="text-[11px] text-muted-foreground">
                        {t("gdprExpires", {
                          date: formatDate(req.expires_at),
                        })}
                      </span>
                    )}
                  </div>
                  <span className="text-[11px] text-muted-foreground">
                    {formatDateTime(req.created_at)}
                  </span>
                </div>
                {req.file_url ? (
                  <a
                    href={req.file_url}
                    target="_blank"
                    rel="noreferrer"
                    className="text-xs text-cyan-700 underline-offset-2 hover:underline"
                  >
                    {t("gdprDownloadJson")}
                  </a>
                ) : (
                  <span className="text-xs text-muted-foreground">
                    {t("gdprFileUnavailable")}
                  </span>
                )}
              </li>
            ))}
          </ul>
        )}
      </section>
    </div>
  );
}
