"use client";

import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import {
  SUBJECT_AREAS,
  type SubjectArea,
  useSubjectAreaLabel,
} from "@/lib/subject-areas";

/** HRP-1281: one of the subject areas, or none - `noneLabel` says what none
 *  means where the picker sits. */
export function SubjectAreaSelect({
  value,
  onChange,
  noneLabel,
  testId,
  disabled,
}: {
  value: SubjectArea | null;
  onChange: (value: SubjectArea | null) => void;
  noneLabel: string;
  testId: string;
  disabled?: boolean;
}) {
  const label = useSubjectAreaLabel();
  return (
    <Select
      value={value ?? ""}
      onValueChange={(next) => onChange((next || null) as SubjectArea | null)}
      disabled={disabled}
    >
      <SelectTrigger className="w-full" data-testid={testId}>
        {/* HRP-59: always a string, never the raw key. */}
        <SelectValue>{value ? label(value) : noneLabel}</SelectValue>
      </SelectTrigger>
      <SelectContent>
        <SelectItem value="">{noneLabel}</SelectItem>
        {SUBJECT_AREAS.map((key) => (
          <SelectItem key={key} value={key}>
            {label(key)}
          </SelectItem>
        ))}
      </SelectContent>
    </Select>
  );
}
