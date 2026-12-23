import type { ContainerStatus } from "@/lib/api/work";
import { BADGE_COLOR } from "@/lib/badge-tones";

/** HRP-1255: the status chip of a process or a project - one look on its
 * page and on its row of the list. */
export const CONTAINER_STATUS_COLOR: Record<ContainerStatus, string> = {
  draft: BADGE_COLOR.neutral,
  active: BADGE_COLOR.green,
  archived: BADGE_COLOR.neutral,
};
