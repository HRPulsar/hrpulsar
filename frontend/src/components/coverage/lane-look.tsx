// HRP-1280: how a lane looks wherever it shows - the map's columns, the
// table's icon, the panel's chip, the hours bars and the list's mini bar.

import { Bot, UserCheck, UserRound } from "lucide-react";

import type { Lane } from "@/components/coverage/process-lanes";

export const LANE_LOOK: Record<
  Lane,
  { stripe: string; card: string; chip: string; fg: string; bar: string }
> = {
  ai: {
    stripe: "bg-indigo-50/60 dark:bg-indigo-950/20",
    card: "border-indigo-200 dark:border-indigo-900",
    chip: "bg-indigo-50 text-indigo-800 dark:bg-indigo-950 dark:text-indigo-200",
    fg: "text-indigo-800 dark:text-indigo-300",
    bar: "bg-indigo-600",
  },
  review: {
    stripe: "bg-sky-50/70 dark:bg-sky-950/20",
    card: "border-sky-200 dark:border-sky-900",
    chip: "bg-sky-100 text-sky-800 dark:bg-sky-950 dark:text-sky-200",
    fg: "text-sky-800 dark:text-sky-300",
    bar: "bg-sky-400",
  },
  people: {
    stripe: "bg-amber-50/60 dark:bg-amber-950/20",
    card: "border-amber-200 dark:border-amber-900",
    chip: "bg-amber-100 text-amber-800 dark:bg-amber-950 dark:text-amber-200",
    fg: "text-amber-800 dark:text-amber-300",
    bar: "bg-amber-500",
  },
};

export function LaneIcon({ lane, className = "size-4" }: { lane: Lane; className?: string }) {
  if (lane === "ai") return <Bot className={className} aria-hidden="true" />;
  if (lane === "review") return <UserCheck className={className} aria-hidden="true" />;
  return <UserRound className={className} aria-hidden="true" />;
}

/** The orange dot of a step something is still open on. */
export function ActionDot() {
  return <span className="inline-block size-1.5 shrink-0 rounded-full bg-orange-500" aria-hidden="true" />;
}
