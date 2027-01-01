"use client";

import { useId, useRef, useState } from "react";
import { useTranslations } from "next-intl";
import { toast } from "sonner";

import { ConfirmDialog } from "@/components/confirm-dialog";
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
import { Textarea } from "@/components/ui/textarea";
import { useUnsavedChangesGuard } from "@/hooks/use-unsaved-changes-guard";
import { ApiError, errorText } from "@/lib/api";
import { type BotSkillVersionText, botSkillsApi } from "@/lib/api/bot-skills";

/** The refusals that are about the text itself: too long, or not a skill. */
const TEXT_IS_WRONG = [413, 422];

/** HRP-1361: the text of one version, saved as the next number. A refusal
 * leaves the dialog open with the text in it. */
export function EditSkillDialog({
  skillId,
  version,
  isCurrent,
  onClose,
  onSaved,
  onRefused,
}: {
  skillId: string;
  /** The version the text starts from. */
  version: BotSkillVersionText;
  isCurrent: boolean;
  onClose: () => void;
  onSaved: () => void;
  onRefused: (err: unknown) => void;
}) {
  const t = useTranslations("botSkills");
  const tc = useTranslations("common");
  // A textarea holds "\n" only; compared as stored, a Windows file would
  // count as edited from the first keystroke on.
  const [initial] = useState(() => version.body.replace(/\r\n?/g, "\n"));
  const [text, setText] = useState(initial);
  const errorId = useId();
  const [error, setError] = useState<string | null>(null);
  const [invalid, setInvalid] = useState(false);
  const [busy, setBusy] = useState(false);
  const [discarding, setDiscarding] = useState(false);
  const sending = useRef(false);
  const dirty = text !== initial;
  useUnsavedChangesGuard(dirty);

  function close() {
    if (busy) return;
    if (dirty) setDiscarding(true);
    else onClose();
  }

  async function save() {
    if (sending.current) return;
    // The current text again is no new version; an old one's is.
    if (!dirty && isCurrent) return onClose();
    sending.current = true;
    setBusy(true);
    setError(null);
    setInvalid(false);
    try {
      const skill = await botSkillsApi.writeVersion(skillId, text);
      toast.success(t("versionPublished", { version: skill.current_version }));
      onSaved();
    } catch (err) {
      setError(errorText(err, t("actionFailed")));
      setInvalid(err instanceof ApiError && TEXT_IS_WRONG.includes(err.status));
      sending.current = false;
      setBusy(false);
      onRefused(err);
    }
  }

  return (
    <>
      <Dialog open disablePointerDismissal onOpenChange={(open) => !open && close()}>
        <DialogContent className="sm:max-w-3xl" data-testid="bot-skill-edit-dialog">
          <DialogHeader>
            <DialogTitle>{t("editTitle", { version: version.version })}</DialogTitle>
            <DialogDescription>{t("editText")}</DialogDescription>
          </DialogHeader>
          <Textarea
            value={text}
            onChange={(e) => setText(e.target.value)}
            readOnly={busy}
            aria-label={t("editLabel")}
            aria-invalid={invalid}
            aria-describedby={error === null ? undefined : errorId}
            spellCheck={false}
            className="field-sizing-fixed h-[55vh] resize-none font-mono text-xs md:text-xs"
            data-testid="bot-skill-edit-input"
          />
          <FormErrorBanner id={errorId} message={error} testId="bot-skill-edit-error" />
          <DialogFooter>
            <Button
              variant="outline"
              disabled={busy}
              onClick={close}
              data-testid="bot-skill-edit-btn-cancel"
            >
              {tc("cancel")}
            </Button>
            <Button
              disabled={busy}
              onClick={() => void save()}
              data-testid="bot-skill-edit-btn-save"
            >
              {busy ? t("saving") : t("save")}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
      <ConfirmDialog
        open={discarding}
        onOpenChange={setDiscarding}
        title={t("discardTitle")}
        description={t("discardText")}
        confirmLabel={t("discard")}
        onConfirm={onClose}
        confirmTestId="bot-skill-edit-btn-discard"
        cancelTestId="bot-skill-edit-btn-keep"
      />
    </>
  );
}
