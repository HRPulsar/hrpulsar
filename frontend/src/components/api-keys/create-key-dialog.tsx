"use client";

import { type FormEvent, useId, useRef, useState } from "react";
import { useTranslations } from "next-intl";

import { CopyBox } from "@/components/api-keys/copy-box";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { FormErrorBanner } from "@/components/ui/form-error";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { useUnsavedChangesGuard } from "@/hooks/use-unsaved-changes-guard";
import { errorText } from "@/lib/api";
import { type ApiKey, apiKeysApi } from "@/lib/api/api-keys";

/** HRP-1364: a name, then the key. The value lives in this dialog only and
 * goes with it, so only the button closes the second step. */
export function CreateKeyDialog({
  onClose,
  onCreated,
}: {
  onClose: () => void;
  onCreated: (key: ApiKey) => void;
}) {
  const t = useTranslations("apiKeys");
  const tc = useTranslations("common");
  const id = useId();
  const [name, setName] = useState("");
  const [secret, setSecret] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  // The state disables the button only after a render; two clicks may come
  // before it.
  const sending = useRef(false);
  const nameless = !name.trim();
  // A reload or a language change would lose the only copy without a word.
  useUnsavedChangesGuard(secret !== null);

  async function create(e: FormEvent) {
    e.preventDefault();
    if (nameless || sending.current) return;
    sending.current = true;
    setBusy(true);
    setError(null);
    try {
      const { key, ...row } = await apiKeysApi.create(name.trim());
      setSecret(key);
      onCreated(row);
    } catch (err) {
      setError(errorText(err, t("actionFailed")));
      sending.current = false;
    }
    setBusy(false);
  }

  return (
    <Dialog
      open
      disablePointerDismissal
      onOpenChange={(open) => !open && !busy && secret === null && onClose()}
    >
      <DialogContent
        className="sm:max-w-lg"
        showCloseButton={secret === null}
        data-testid="api-keys-create-dialog"
      >
        {secret === null ? (
          <form className="grid gap-4" onSubmit={(e) => void create(e)}>
            <DialogHeader>
              <DialogTitle>{t("createTitle")}</DialogTitle>
            </DialogHeader>
            <div className="space-y-2">
              <Label htmlFor={id}>{t("name")}</Label>
              <Input
                id={id}
                value={name}
                onChange={(e) => setName(e.target.value)}
                readOnly={busy}
                required
                maxLength={255}
                autoComplete="off"
                placeholder={t("namePlaceholder")}
                aria-describedby={`${id}-limit`}
                data-testid="api-keys-input-name"
              />
              <p
                id={`${id}-limit`}
                className="text-sm text-muted-foreground"
                data-testid="api-keys-limit"
              >
                {t("limit")}
              </p>
            </div>
            <FormErrorBanner message={error} testId="api-keys-create-error" />
            <DialogFooter>
              <Button
                type="button"
                variant="outline"
                disabled={busy}
                onClick={onClose}
                data-testid="api-keys-btn-cancel"
              >
                {tc("cancel")}
              </Button>
              <Button type="submit" disabled={busy || nameless} data-testid="api-keys-btn-submit">
                {busy ? t("creating") : t("create")}
              </Button>
            </DialogFooter>
          </form>
        ) : (
          <>
            <DialogHeader>
              <DialogTitle>{t("createdTitle", { name: name.trim() })}</DialogTitle>
              <DialogDescription className="font-medium text-orange-700 dark:text-orange-400">
                {t("once")}
              </DialogDescription>
            </DialogHeader>
            <CopyBox text={secret} label={t("key")} testId="api-keys-secret" autoFocus />
            <DialogFooter>
              <Button onClick={onClose} data-testid="api-keys-btn-done">
                {t("done")}
              </Button>
            </DialogFooter>
          </>
        )}
      </DialogContent>
    </Dialog>
  );
}
