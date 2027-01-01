"use client";

// HRP-1287: a step dragged into another lane of its row - a second way into
// the panel's "Change the split by hand": the same manual mode, sent after a
// confirmation. The hours come from the reloaded coverage, never from here.

import { type CSSProperties, type ReactNode, useEffect, useRef, useState } from "react";
import { useTranslations } from "next-intl";
import {
  type Active,
  DndContext,
  type DragEndEvent,
  type DraggableAttributes,
  type DraggableSyntheticListeners,
  KeyboardCode,
  type KeyboardCoordinateGetter,
  KeyboardSensor,
  type Modifier,
  type Over,
  PointerSensor,
  type UniqueIdentifier,
  useDraggable,
  useDroppable,
  useSensor,
  useSensors,
} from "@dnd-kit/core";
import { CSS } from "@dnd-kit/utilities";

import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { useSaveStep } from "@/components/coverage/process-context";
import { LANES, LANE_LABEL, LANE_MODE, type Lane, laneOf } from "@/components/coverage/process-lanes";
import type { CoverageStep, StepPatch } from "@/lib/api/work";

/** Resolves whether the change landed (`useSaveStep`). */
type SaveStep = (stepId: string, patch: StepPatch) => Promise<boolean>;

interface LaneMove {
  row: CoverageStep;
  lane: Lane;
}

/** The question by the lane the step lands in. */
const QUESTION: Record<Lane, string> = {
  ai: "moveConfirmAi",
  review: "moveConfirmReview",
  people: "moveConfirmPeople",
};

/** A card moves along its row only: its position in the process stays. */
const alongRow: Modifier = ({ transform }) => ({ ...transform, y: 0 });

/** The lane a droppable id (`{step_id}:{lane}`) stands for. */
const laneOfCell = (over: Over): Lane => String(over.id).split(":")[1] as Lane;

/** ArrowLeft / ArrowRight take a card to the middle of the next lane's cell
 * of its row: one press, one lane. Other keys do not move it. */
const byLane: KeyboardCoordinateGetter = (event, { active, currentCoordinates, context }) => {
  const step = event.code === KeyboardCode.Right ? 1 : event.code === KeyboardCode.Left ? -1 : 0;
  const card = context.collisionRect;
  if (!step || !card) return undefined;
  const cells = LANES.map((lane) => context.droppableRects.get(`${active}:${lane}`));
  const middle = card.left + card.width / 2;
  const at = cells.findIndex((cell) => cell && middle >= cell.left && middle < cell.right);
  const next = at < 0 ? undefined : cells[at + step];
  if (!next) return undefined;
  return { x: next.left + (next.width - card.width) / 2, y: currentCoordinates.y };
};

export function LaneMoveContext({
  steps,
  children,
}: {
  steps: CoverageStep[];
  children: ReactNode;
}) {
  const t = useTranslations("coverage");
  const saveStep = useSaveStep();
  const [move, setMove] = useState<LaneMove | null>(null);
  const sensors = useSensors(
    // A click opens the panel; a drag starts once the pointer moves 6 px.
    useSensor(PointerSensor, { activationConstraint: { distance: 6 } }),
    // Enter opens the panel, as on any button; Space picks the card up.
    useSensor(KeyboardSensor, {
      keyboardCodes: {
        start: [KeyboardCode.Space],
        cancel: [KeyboardCode.Esc],
        end: [KeyboardCode.Space, KeyboardCode.Enter, KeyboardCode.Tab],
      },
      coordinateGetter: byLane,
    }),
  );
  const rowOf = (id: UniqueIdentifier) => steps.find((s) => s.step_id === id);
  const onDragEnd = ({ active, over }: DragEndEvent) => {
    if (!over) return;
    const [stepId, lane] = String(over.id).split(":") as [string, Lane];
    const row = rowOf(active.id);
    if (row && row.step_id === stepId && laneOf(row) !== lane) setMove({ row, lane });
  };

  // The moved card comes back in another lane's cell once the coverage
  // reloads - a new element: the keyboard goes back to it there, once.
  const moved = useRef<LaneMove | null>(null);
  useEffect(() => {
    const done = moved.current;
    const card =
      done && document.querySelector<HTMLElement>(`[data-testid="coverage-match-row-${done.row.step_id}"]`);
    if (!done || card?.dataset.lane !== done.lane) return;
    moved.current = null;
    card.focus();
  }, [steps]);
  // Only a move that landed: one whose save failed never shows up, and the
  // same step reaching that lane later by the panel's menu is not this move.
  const confirm: SaveStep = async (stepId, patch) => {
    const landed = await saveStep(stepId, patch);
    if (landed) moved.current = move;
    return landed;
  };

  // What a screen reader hears: the step's title and the lane's name, not
  // dnd-kit's ids - and Space, not Enter, picks a card up.
  const title = (id: UniqueIdentifier) => rowOf(id)?.title ?? "";
  const laneName = (over: Over) => t(LANE_LABEL[laneOfCell(over)]);
  const accessibility = {
    screenReaderInstructions: { draggable: t("dragInstructions") },
    announcements: {
      onDragStart: ({ active }: { active: Active }) => t("dragPicked", { step: title(active.id) }),
      onDragOver: ({ active, over }: { active: Active; over: Over | null }) =>
        over ? t("dragOver", { step: title(active.id), lane: laneName(over) }) : undefined,
      onDragEnd: ({ active, over }: { active: Active; over: Over | null }) => {
        const row = rowOf(active.id);
        return over && row && laneOf(row) !== laneOfCell(over)
          ? t("dragDropped", { step: row.title, lane: laneName(over) })
          : t("dragCancelled", { step: title(active.id) });
      },
      onDragCancel: ({ active }: { active: Active }) => t("dragCancelled", { step: title(active.id) }),
    },
  };
  return (
    <DndContext sensors={sensors} modifiers={[alongRow]} onDragEnd={onDragEnd} accessibility={accessibility}>
      {children}
      <LaneMoveDialog move={move} onClose={() => setMove(null)} onConfirm={confirm} />
    </DndContext>
  );
}

/** A step's card, draggable while `enabled`: what to put on its element. */
export function DragCard({
  stepId,
  enabled,
  children,
}: {
  stepId: string;
  enabled: boolean;
  children: (drag: {
    ref: (el: HTMLElement | null) => void;
    attributes?: DraggableAttributes;
    listeners?: DraggableSyntheticListeners;
    style?: CSSProperties;
    dragging: boolean;
  }) => ReactNode;
}) {
  const t = useTranslations("coverage");
  const { setNodeRef, attributes, listeners, transform, isDragging } = useDraggable({
    id: stepId,
    disabled: !enabled,
    attributes: { roleDescription: t("dragRole") },
  });
  return children({
    ref: setNodeRef,
    attributes: enabled ? attributes : undefined,
    listeners: enabled ? listeners : undefined,
    style: transform ? { transform: CSS.Translate.toString(transform) } : undefined,
    dragging: isDragging,
  });
}

/** A lane's cell of one step's row: where that step can land. */
export function LaneCell({
  stepId,
  lane,
  enabled,
  className,
  children,
}: {
  stepId: string;
  lane: Lane;
  enabled: boolean;
  className: string;
  children: ReactNode;
}) {
  const { setNodeRef, isOver } = useDroppable({ id: `${stepId}:${lane}`, disabled: !enabled });
  return (
    <div ref={setNodeRef} className={`${className} ${isOver && !children ? "ring-2 ring-inset ring-primary/40" : ""}`}>
      {children}
    </div>
  );
}

export function LaneMoveDialog({
  move,
  onClose,
  onConfirm,
}: {
  move: LaneMove | null;
  onClose: () => void;
  onConfirm: SaveStep;
}) {
  const t = useTranslations("coverage");
  const tc = useTranslations("common");
  const [busy, setBusy] = useState(false);
  // The question stays while the window closes, not blank for its fade.
  const [shown, setShown] = useState(move);
  if (move && move !== shown) setShown(move);
  const confirm = async () => {
    if (!move) return;
    setBusy(true);
    try {
      await onConfirm(move.row.step_id, { manual_mode: LANE_MODE[move.lane] });
      onClose();
    } finally {
      setBusy(false);
    }
  };
  return (
    // Once Confirm is pressed the change lands: Esc cannot pretend otherwise.
    <Dialog open={!!move} onOpenChange={(open) => !open && !busy && onClose()}>
      <DialogContent data-testid="coverage-move-dialog">
        <DialogHeader>
          <DialogTitle>{shown && t(QUESTION[shown.lane], { step: shown.row.title })}</DialogTitle>
        </DialogHeader>
        <DialogFooter>
          <Button variant="outline" onClick={onClose} disabled={busy} data-testid="coverage-move-cancel">
            {tc("cancel")}
          </Button>
          <Button onClick={() => void confirm()} disabled={busy} data-testid="coverage-move-confirm">
            {t("confirm")}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
