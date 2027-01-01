"use client";

import Link from "next/link";
import { useTranslations } from "next-intl";

import { Button } from "@/components/ui/button";
import { usePermissions } from "@/hooks/use-permissions";

/** How the text gets to a bot. Copy and Download are in the header of the
 * page; here is when to use which. */
export function UseInSystem({
  restricted,
  onOpenAccess,
}: {
  /** API and MCP hand out only what the whole company reads. */
  restricted: boolean;
  /** Absent for whoever does not change the access. */
  onOpenAccess?: () => void;
}) {
  const t = useTranslations("botSkills");
  const { isAdmin } = usePermissions();
  return (
    <section className="space-y-2 rounded-xl border bg-card p-4" data-testid="bot-skill-use">
      <h2 className="font-medium">{t("useTitle")}</h2>
      <ul className="list-disc space-y-1.5 pl-5 text-sm">
        <li>{t("useDownload")}</li>
        <li>{t("useCopy")}</li>
        <li>
          {t("useApi")}{" "}
          {isAdmin ? (
            <Link
              href="/settings/api-keys"
              className="text-primary underline"
              data-testid="bot-skill-use-link-keys"
            >
              {t("useKeyLink")}
            </Link>
          ) : (
            t("useKeyAsk")
          )}
        </li>
      </ul>
      {restricted && (
        <div className="space-y-2 rounded-md bg-muted p-3 text-sm" data-testid="bot-skill-use-restricted">
          <p>{t("useRestricted")}</p>
          {onOpenAccess && (
            <Button
              size="sm"
              variant="outline"
              onClick={onOpenAccess}
              data-testid="bot-skill-use-btn-access"
            >
              {t("access")}
            </Button>
          )}
        </div>
      )}
    </section>
  );
}
