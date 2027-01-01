"use client";

import { useRef, useState } from "react";
import { useTranslations } from "next-intl";
import { FileText } from "lucide-react";
import { toast } from "sonner";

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
import { errorText } from "@/lib/api";
import { type BotSkill, type BotSkillUpload, botSkillsApi } from "@/lib/api/bot-skills";

/** HRP-1361: one `.md` or `.zip` goes to the library. What the file is - a
 * new skill, a version of a known one, a refusal - the server says; the
 * dialog stays open on a refusal and shows its reason. */
export function UploadSkillDialog({
  skill: target,
  onClose,
  onUploaded,
  onRefused,
}: {
  /** The skill whose next version the file is; without it the file's `name`
   * decides. */
  skill?: Pick<BotSkill, "id" | "name">;
  onClose: () => void;
  onUploaded: (skill: BotSkillUpload) => void;
  onRefused?: (err: unknown) => void;
}) {
  const t = useTranslations("botSkills");
  const tc = useTranslations("common");
  const input = useRef<HTMLInputElement>(null);
  const [file, setFile] = useState<File | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  // The state disables the button only after a render; two clicks may come
  // before it.
  const sending = useRef(false);

  async function submit() {
    if (!file || sending.current) return;
    sending.current = true;
    setBusy(true);
    setError(null);
    try {
      const skill = await botSkillsApi.upload(file, target?.id);
      toast.success(
        skill.created
          ? t("uploadedNew", { title: skill.title })
          : t("uploadedVersion", { title: skill.title, version: skill.version }),
        skill.ignored_files > 0
          ? { description: t("uploadedIgnored", { count: skill.ignored_files }) }
          : undefined,
      );
      onUploaded(skill);
    } catch (err) {
      setError(errorText(err, t("uploadFailed")));
      sending.current = false;
      setBusy(false);
      onRefused?.(err);
    }
  }

  return (
    // While the file is on its way the dialog stays: its answer opens the skill.
    <Dialog open onOpenChange={(open) => !open && !busy && onClose()}>
      <DialogContent className="sm:max-w-md" data-testid="bot-skills-upload-dialog">
        <DialogHeader>
          <DialogTitle>{target ? t("uploadVersion") : t("upload")}</DialogTitle>
          <DialogDescription>
            {target ? t("uploadVersionText", { name: target.name }) : t("uploadText")}
          </DialogDescription>
        </DialogHeader>
        <input
          ref={input}
          type="file"
          accept=".md,.zip"
          className="hidden"
          onChange={(e) => {
            const picked = e.target.files?.[0];
            if (picked) {
              setFile(picked);
              setError(null);
            }
            // The same file, corrected on the disk, may be picked again.
            e.target.value = "";
          }}
          data-testid="bot-skills-upload-input"
        />
        <div className="flex min-w-0 items-center gap-3">
          <Button
            type="button"
            variant="outline"
            disabled={busy}
            onClick={() => input.current?.click()}
            data-testid="bot-skills-upload-btn-choose"
          >
            <FileText className="size-4" />
            {t("chooseFile")}
          </Button>
          <span
            className="min-w-0 truncate text-sm text-muted-foreground"
            aria-live="polite"
            data-testid="bot-skills-upload-file"
          >
            {file ? file.name : t("noFile")}
          </span>
        </div>
        <FormErrorBanner message={error} testId="bot-skills-upload-error" />
        <DialogFooter>
          <Button
            type="button"
            variant="outline"
            disabled={busy}
            onClick={onClose}
            data-testid="bot-skills-upload-btn-cancel"
          >
            {tc("cancel")}
          </Button>
          <Button
            type="button"
            disabled={!file || busy}
            onClick={() => void submit()}
            data-testid="bot-skills-upload-btn-submit"
          >
            {busy ? t("uploading") : t("uploadSubmit")}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
