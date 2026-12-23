"use client";

import { useCallback, useState } from "react";
import { useRouter } from "next/navigation";
import { useTranslations } from "next-intl";
import { Settings2, UserPlus } from "lucide-react";
import { Button } from "@/components/ui/button";
import {
  Card,
  CardContent,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";
import {
  AddCandidateDialog,
  InternalCandidatesBlock,
  VacancyCandidatesTable,
  VacancyStagesDrawer,
} from "@/components/recruitment";
import { usePermissions } from "@/hooks/use-permissions";
import { api } from "@/lib/api";

interface VacancyCandidatesSectionProps {
  vacancyId: string;
  count: number;
  /** HRP-836: a closed or cancelled vacancy's candidates are read-only. */
  readOnly?: boolean;
  /** HRP-427: the first candidate opens a draft vacancy — the page re-reads
   *  its status when the count moves. */
  onCountChange?: (count: number) => void;
}

export function VacancyCandidatesSection({
  vacancyId,
  count,
  readOnly = false,
  onCountChange,
}: VacancyCandidatesSectionProps) {
  const t = useTranslations("recruitment");
  const router = useRouter();
  const [open, setOpen] = useState(false);
  const [stagesOpen, setStagesOpen] = useState(false);
  const [reloadToken, setReloadToken] = useState(0);
  const [currentCount, setCurrentCount] = useState(count);
  // HRP-830: the funnel and the candidate list are `manage` on
  // recruitment; a `view` holder reads the table.
  const canManage =
    usePermissions().canManageSection("recruitment") && !readOnly;

  const triggerReload = useCallback(() => {
    setReloadToken((n) => n + 1);
  }, []);

  const countChanged = useCallback(
    (n: number) => {
      setCurrentCount(n);
      onCountChange?.(n);
    },
    [onCountChange],
  );
  // HRP-1322: a read cut at the table's limit does not say how many people
  // the vacancy holds - the vacancy does.
  const rowCountChanged = useCallback(
    (n: number | null) => {
      if (n !== null) return countChanged(n);
      api
        .get<{ candidates_count?: number }>(`/recruitment/vacancies/${vacancyId}`)
        .then((v) => countChanged(v.candidates_count ?? 0))
        .catch(() => {
          /* the count shown stands until the next read */
        });
    },
    [countChanged, vacancyId],
  );

  return (
    <Card data-testid="vacancy-section-candidates" id="candidates">
      {/* HRP-1331: on a phone the buttons go to the next line, not off the card. */}
      <CardHeader className="flex flex-row flex-wrap items-center justify-between gap-2">
        <CardTitle>
          {t("candidatesTitle")}{" "}
          <span className="text-sm font-normal text-muted-foreground">
            ({currentCount})
          </span>
        </CardTitle>
        {canManage && (
          <div className="flex flex-wrap items-center gap-2">
            <Button
              size="sm"
              variant="outline"
              onClick={() => setStagesOpen(true)}
              data-testid="vacancy-stage-manage-btn"
            >
              <Settings2 className="mr-1 size-4" /> {t("vacancyManageStages")}
            </Button>
            <Button
              size="sm"
              onClick={() => setOpen(true)}
              data-testid="vacancy-section-candidates-add-btn"
            >
              <UserPlus className="mr-1 size-4" /> {t("candidateAddButton")}
            </Button>
          </div>
        )}
      </CardHeader>
      <CardContent>
        {/* HRP-667: the internal shortlist sits above the external one —
            "who do we already have" is the question that comes first. It
            reads the posting precondition (HRP-687) each time the tab opens:
            the competences live on Overview, and a tab not shown is not
            mounted. */}
        <InternalCandidatesBlock
          vacancyId={vacancyId}
          onAdded={triggerReload}
          readOnly={readOnly}
        />
        <VacancyCandidatesTable
          vacancyId={vacancyId}
          reloadToken={reloadToken}
          total={currentCount}
          onRowCountChange={rowCountChanged}
          readOnly={readOnly}
        />
      </CardContent>

      <AddCandidateDialog
        vacancyId={vacancyId}
        open={open}
        onOpenChange={setOpen}
        onCandidatesChanged={triggerReload}
        onManualCreated={(candidateId) =>
          router.push(
            `/recruitment/candidates/${candidateId}?vacancyId=${vacancyId}`,
          )
        }
      />
      <VacancyStagesDrawer
        vacancyId={vacancyId}
        open={stagesOpen}
        onOpenChange={setStagesOpen}
        onSaved={triggerReload}
      />
    </Card>
  );
}
