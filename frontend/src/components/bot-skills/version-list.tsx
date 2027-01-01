"use client";

import { useTranslations } from "next-intl";
import { Download } from "lucide-react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import type { BotSkillVersion, SkillVersionSource } from "@/lib/api/bot-skills";
import { formatDateTime } from "@/lib/date-format";
import { cn } from "@/lib/utils";

const VERSION_SOURCE_LABEL: Record<SkillVersionSource, string> = {
  coverage: "versionCoverage",
  upload: "versionUpload",
  edit: "versionEdit",
  restore: "versionRestore",
};

/** The history of a skill, newest first. A version is never deleted. */
export function SkillVersionList({
  versions,
  current,
  opened,
  onOpen,
  onDownload,
  onMakeCurrent,
}: {
  versions: BotSkillVersion[];
  current: number;
  opened: number;
  onOpen: (version: number) => void;
  onDownload: (version: number) => void;
  /** Absent for whoever only reads. */
  onMakeCurrent?: (version: number) => void;
}) {
  const t = useTranslations("botSkills");
  return (
    <ul className="max-h-[60vh] space-y-2 overflow-y-auto" data-testid="bot-skill-versions">
      {versions.map((v) => (
        <li
          key={v.version}
          aria-current={v.version === opened || undefined}
          className={cn("space-y-2 rounded-lg border p-3", v.version === opened && "bg-muted/60")}
          data-testid={`bot-skill-version-${v.version}`}
        >
          <div className="flex items-center justify-between gap-2">
            <span className="font-medium">{t("versionNumber", { version: v.version })}</span>
            {v.version === current && <Badge>{t("colCurrent")}</Badge>}
          </div>
          <p className="text-xs text-muted-foreground wrap-anywhere">
            {[
              formatDateTime(v.created_at),
              v.author_name || "—",
              t(VERSION_SOURCE_LABEL[v.source]),
            ].join(" · ")}
          </p>
          <div className="flex flex-wrap gap-1">
            <Button
              size="xs"
              variant="outline"
              aria-label={t("versionOpenAria", { version: v.version })}
              onClick={() => onOpen(v.version)}
              data-testid={`bot-skill-version-${v.version}-btn-open`}
            >
              {t("open")}
            </Button>
            <Button
              size="xs"
              variant="ghost"
              aria-label={t("versionDownloadAria", { version: v.version })}
              onClick={() => onDownload(v.version)}
              data-testid={`bot-skill-version-${v.version}-btn-download`}
            >
              <Download className="size-3" />
              {t("download")}
            </Button>
            {onMakeCurrent && v.version !== current && (
              <Button
                size="xs"
                variant="ghost"
                aria-label={t("makeCurrentAria", { version: v.version })}
                onClick={() => onMakeCurrent(v.version)}
                data-testid={`bot-skill-btn-make-current-${v.version}`}
              >
                {t("makeCurrent")}
              </Button>
            )}
          </div>
        </li>
      ))}
    </ul>
  );
}
