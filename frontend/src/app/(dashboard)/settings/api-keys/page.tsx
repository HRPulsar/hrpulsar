"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import Link from "next/link";
import { useTranslations } from "next-intl";
import { Plus } from "lucide-react";
import { toast } from "sonner";

import { CopyBox } from "@/components/api-keys/copy-box";
import { CreateKeyDialog } from "@/components/api-keys/create-key-dialog";
import { ConfirmDialog } from "@/components/confirm-dialog";
import { LoadErrorState } from "@/components/load-error-state";
import { RequireRole } from "@/components/require-role";
import { Button } from "@/components/ui/button";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { errorText } from "@/lib/api";
import { type ApiKey, type ApiKeyList, type ApiKeyScope, apiKeysApi } from "@/lib/api/api-keys";
import { formatDate, formatDateTime } from "@/lib/date-format";

const SCOPE_LABEL = {
  full: "scopeFull",
  "skills:read": "scopeSkills",
} as const satisfies Record<ApiKeyScope, string>;

/** The name an assistant lists the server under: neutral, for the
 * installations with a brand of their own. */
const SERVER = "bot-skills";
// `Authorization` and not `X-API-Key`: proxies keep it out of their logs.
const AUTHORIZATION = "Bearer YOUR_KEY";
// The one header the REST endpoints of the library read.
const REST_HEADER = "X-API-Key: YOUR_KEY";

const claudeCode = (url: string) =>
  `claude mcp add --transport http --scope user ${SERVER} ${url} --header "Authorization: ${AUTHORIZATION}"`;
const cursor = (url: string) =>
  JSON.stringify(
    { mcpServers: { [SERVER]: { url, headers: { Authorization: AUTHORIZATION } } } },
    null,
    2,
  );

export default function ApiKeysPage() {
  return (
    <RequireRole admin>
      <ApiKeys />
    </RequireRole>
  );
}

/** HRP-1364: the keys of the company, and how an assistant or a system of the
 * company connects with one. */
function ApiKeys() {
  const t = useTranslations("apiKeys");
  const tc = useTranslations("common");
  const [data, setData] = useState<ApiKeyList | null>(null);
  const [failed, setFailed] = useState(false);
  const [creating, setCreating] = useState(false);
  const [revoking, setRevoking] = useState<ApiKey | null>(null);
  const [busy, setBusy] = useState(false);
  // Takes the focus after the confirm: its Revoke, or itself once revoked.
  const revokingRow = useRef<HTMLTableRowElement>(null);

  const load = useCallback(
    () => apiKeysApi.list().then(setData, () => setFailed(true)),
    [],
  );

  useEffect(() => {
    void load();
  }, [load]);

  const setItems = (change: (items: ApiKey[]) => ApiKey[]) =>
    setData((now) => now && { ...now, items: change(now.items) });

  async function revoke(id: string) {
    setBusy(true);
    try {
      await apiKeysApi.revoke(id);
      setItems((items) => items.map((k) => (k.id === id ? { ...k, is_active: false } : k)));
      toast.success(t("revokedToast"));
      setRevoking(null);
    } catch (err) {
      toast.error(errorText(err, t("actionFailed")));
    }
    setBusy(false);
  }

  const nothingToRead =
    data?.visible_skills === 0 &&
    data.items.some((k) => k.is_active && k.scope === "skills:read");

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div className="max-w-3xl min-w-0 space-y-1">
          <h1 className="text-2xl font-semibold" data-testid="api-keys-heading">
            {t("title")}
          </h1>
          <p className="text-sm text-muted-foreground" data-testid="api-keys-reads">
            {t("reads")}
          </p>
        </div>
        {data && (
          <Button onClick={() => setCreating(true)} data-testid="api-keys-btn-create">
            <Plus className="size-4" />
            {t("create")}
          </Button>
        )}
      </div>

      {!data ? (
        failed ? (
          <LoadErrorState
            onRetry={() => {
              setFailed(false);
              void load();
            }}
            testIdPrefix="api-keys"
          />
        ) : (
          <div className="py-12 text-center text-muted-foreground">{tc("loading")}</div>
        )
      ) : (
        <>
          {data.items.length === 0 ? (
            <div
              className="rounded-lg border border-dashed p-12 text-center text-muted-foreground"
              data-testid="api-keys-empty"
            >
              {t("empty")}
            </div>
          ) : (
            <div className="rounded-xl border bg-card">
              <Table data-testid="api-keys-table">
                <TableHeader>
                  <TableRow>
                    <TableHead className="px-3">{t("name")}</TableHead>
                    <TableHead>{t("key")}</TableHead>
                    <TableHead>{t("colScope")}</TableHead>
                    <TableHead>{t("colCreated")}</TableHead>
                    <TableHead>{t("colLastUsed")}</TableHead>
                    <TableHead className="text-right">{t("colActions")}</TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {data.items.map((key) => (
                    <TableRow
                      key={key.id}
                      ref={key.id === revoking?.id ? revokingRow : undefined}
                      tabIndex={-1}
                      data-testid={`api-keys-row-${key.id}`}
                    >
                      <TableCell className="min-w-40 px-3 py-3 font-medium whitespace-normal wrap-anywhere">
                        {key.name}
                      </TableCell>
                      <TableCell className="font-mono text-xs">{key.prefix}…</TableCell>
                      <TableCell>{t(SCOPE_LABEL[key.scope])}</TableCell>
                      <TableCell className="tabular-nums">{formatDate(key.created_at)}</TableCell>
                      <TableCell className="tabular-nums">
                        {formatDateTime(key.last_used_at, t("neverUsed"))}
                      </TableCell>
                      <TableCell className="text-right">
                        {key.is_active ? (
                          <Button
                            size="sm"
                            variant="outline"
                            aria-label={t("revokeAria", { name: key.name })}
                            onClick={() => setRevoking(key)}
                            data-testid={`api-keys-btn-revoke-${key.id}`}
                          >
                            {t("revoke")}
                          </Button>
                        ) : (
                          <span className="text-muted-foreground">{t("revoked")}</span>
                        )}
                      </TableCell>
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
            </div>
          )}
          {nothingToRead && (
            <p className="rounded-md bg-muted p-3 text-sm" data-testid="api-keys-nothing-to-read">
              {t("nothingToRead")}{" "}
              <Link
                href="/bot-skills"
                className="text-primary underline"
                data-testid="api-keys-link-skills"
              >
                {t("goToSkills")}
              </Link>
            </p>
          )}

          <section className="space-y-4 rounded-xl border bg-card p-4" data-testid="api-keys-mcp">
            <div className="space-y-1">
              <h2 className="font-medium">{t("mcpTitle")}</h2>
              <p className="text-sm text-muted-foreground">{t("mcpText")}</p>
            </div>
            <div className="space-y-1.5">
              <h3 className="text-sm font-medium">{t("mcpUrl")}</h3>
              <CopyBox text={data.mcp_url} label={t("mcpUrl")} testId="api-keys-mcp-url" />
            </div>
            <div className="space-y-1.5">
              <h3 className="text-sm font-medium">{t("mcpClaude")}</h3>
              <CopyBox
                text={claudeCode(data.mcp_url)}
                label={t("mcpClaude")}
                testId="api-keys-mcp-claude"
              />
            </div>
            <div className="space-y-1.5">
              <h3 className="text-sm font-medium">{t("mcpCursor")}</h3>
              <p
                className="text-sm text-muted-foreground"
                data-testid="api-keys-mcp-cursor-warning"
              >
                {t("mcpCursorWarning")}
              </p>
              <CopyBox
                text={cursor(data.mcp_url)}
                label={t("mcpCursor")}
                testId="api-keys-mcp-cursor"
              />
            </div>
          </section>

          <section className="space-y-4 rounded-xl border bg-card p-4" data-testid="api-keys-rest">
            <div className="space-y-1">
              <h2 className="font-medium">{t("restTitle")}</h2>
              <p className="text-sm text-muted-foreground">{t("restText")}</p>
            </div>
            <div className="space-y-1.5">
              <h3 className="text-sm font-medium">{t("restUrl")}</h3>
              <CopyBox
                text={`${data.api_url}/skills`}
                label={t("restUrl")}
                testId="api-keys-rest-url"
              />
            </div>
            <div className="space-y-1.5">
              <h3 className="text-sm font-medium">{t("restHeader")}</h3>
              <CopyBox text={REST_HEADER} label={t("restHeader")} testId="api-keys-rest-header" />
            </div>
          </section>
        </>
      )}

      {creating && (
        <CreateKeyDialog
          onClose={() => setCreating(false)}
          onCreated={(key) => setItems((items) => [key, ...items])}
        />
      )}
      {revoking && (
        <ConfirmDialog
          open
          onOpenChange={(open) => !open && !busy && setRevoking(null)}
          title={t("revokeTitle", { name: revoking.name, prefix: revoking.prefix })}
          description={t("revokeText")}
          confirmLabel={t("revoke")}
          loading={busy}
          onConfirm={() => void revoke(revoking.id)}
          confirmTestId="api-keys-btn-revoke-confirm"
          finalFocus={revokingRow}
        />
      )}
    </div>
  );
}
