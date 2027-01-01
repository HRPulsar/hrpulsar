/**
 * Shared chunked-upload client for interview media (HRP-202 REDO).
 *
 * The candidate-card bulk flow and the interview-detail upload zone both
 * speak the same TUS-style protocol: init -> per-part presigned PUT ->
 * complete. This module owns the protocol so the two surfaces cannot
 * drift; the detail-page zone keeps its own pause/resume UX on top.
 */

import { api, ApiError } from "@/lib/api";
import type {
  InitUploadResponse,
  Interview,
  InterviewType,
  PartUrlResponse,
} from "@/lib/types";

export const MEDIA_MAX_BYTES = 500 * 1024 * 1024;
export const TRANSCRIPT_MAX_BYTES = 10 * 1024 * 1024;

const AUDIO_MIME = new Set([
  "audio/mpeg",
  "audio/mp3",
  "audio/wav",
  "audio/x-wav",
  "audio/wave",
  "audio/mp4",
  "audio/x-m4a",
  "audio/m4a",
]);
const VIDEO_MIME = new Set([
  "video/mp4",
  "video/webm",
  "video/quicktime",
  "video/x-msvideo",
  "video/avi",
]);
const TRANSCRIPT_MIME = new Set(["application/pdf", "text/plain"]);

// Browsers leave `File.type` empty for formats they do not recognise
// (AVI is the usual offender), so extension is the fallback signal.
const EXT_KIND: Record<string, "audio" | "video" | "text_transcript"> = {
  mp3: "audio",
  wav: "audio",
  m4a: "audio",
  mp4: "video",
  webm: "video",
  mov: "video",
  avi: "video",
  pdf: "text_transcript",
  txt: "text_transcript",
};

const EXT_MIME: Record<string, string> = {
  mp3: "audio/mpeg",
  wav: "audio/wav",
  m4a: "audio/x-m4a",
  mp4: "video/mp4",
  webm: "video/webm",
  mov: "video/quicktime",
  avi: "video/x-msvideo",
  pdf: "application/pdf",
  txt: "text/plain",
};

function fileExtension(name: string): string {
  const idx = name.lastIndexOf(".");
  return idx >= 0 ? name.slice(idx + 1).toLowerCase() : "";
}

export function detectKind(
  file: File,
): "audio" | "video" | "text_transcript" | null {
  const mime = (file.type || "").toLowerCase();
  if (AUDIO_MIME.has(mime) || mime.startsWith("audio/")) return "audio";
  if (VIDEO_MIME.has(mime) || mime.startsWith("video/")) return "video";
  if (TRANSCRIPT_MIME.has(mime)) return "text_transcript";
  return EXT_KIND[fileExtension(file.name)] ?? null;
}

/**
 * HRP-405: does uploading a file of `kind` contradict the interview's
 * declared `interviewType`?
 *
 * The backend adopts the uploaded file's kind as `interview.type` on
 * upload/complete, so a mismatch silently rewrites the recruiter's
 * choice — ask first. An interview left as "undecided" (the "I'll decide
 * later" option) has nothing to overwrite and adopts the kind quietly.
 */
export function requiresTypeSwitchConfirm(
  interviewType: InterviewType | null | undefined,
  kind: "audio" | "video" | "text_transcript",
): boolean {
  if (!interviewType || interviewType === "undecided") return false;
  return interviewType !== kind;
}

// Single source of truth for both upload surfaces' <input accept=…>.
export const UPLOAD_ACCEPT_ATTR =
  ".mp3,.wav,.m4a,.mp4,.webm,.mov,.avi,.pdf,.txt," +
  "audio/*,video/*,application/pdf,text/plain";

export function effectiveMime(file: File): string {
  return (
    file.type ||
    EXT_MIME[fileExtension(file.name)] ||
    "application/octet-stream"
  );
}

/** Chunk-upload failure with a stable code so toast boundaries can
 * localize it (recruitment.uploadS3PutFailed / uploadS3NoEtag); the
 * message keeps the technical English for logs and debugging. */
export class UploadError extends Error {
  constructor(
    public readonly code:
      | "s3PutFailed"
      | "s3NoEtag"
      | "s3Unreachable"
      | "sessionExpired",
    message: string,
    public readonly status?: number,
  ) {
    super(message);
    this.name = "UploadError";
  }
}

export async function putChunk(
  url: string,
  chunk: Blob,
  attempt = 0,
): Promise<string> {
  try {
    const res = await fetch(url, { method: "PUT", body: chunk });
    if (!res.ok) {
      throw new UploadError(
        "s3PutFailed",
        `S3 PUT failed (HTTP ${res.status})`,
        res.status,
      );
    }
    const etag = res.headers.get("ETag") || res.headers.get("etag");
    if (!etag) {
      throw new UploadError("s3NoEtag", "S3 did not return an ETag");
    }
    return etag.replace(/"/g, "");
  } catch (err) {
    if (attempt < 2) {
      await new Promise((r) => setTimeout(r, 500 * Math.pow(3, attempt)));
      return putChunk(url, chunk, attempt + 1);
    }
    // HRP-385: fetch rejects with a bare TypeError ("Failed to fetch")
    // when the request never reached storage — a blocked CORS preflight
    // on a cross-origin bucket is the usual cause. Surfacing the raw
    // browser string told nobody anything; give it a stable code so the
    // toast can explain it. See docs/ops/INTERVIEW_UPLOAD_STORAGE_CORS.md.
    if (err instanceof TypeError) {
      throw new UploadError(
        "s3Unreachable",
        `Storage unreachable from the browser: ${err.message}`,
      );
    }
    throw err;
  }
}

/**
 * Abort a failed upload and return the error to show. An upload left for
 * over 24 hours is dropped by the server's cleanup, and the storage only
 * answers it with a 404 (complete, with a 503): the abort says "expired"
 * then, and the user is told to start again. Other refusals keep their text.
 */
export async function abortFailedUpload(
  interviewId: string,
  uploadId: string,
  err: unknown,
): Promise<unknown> {
  try {
    const res = await api.post<{ status?: string } | undefined>(
      `/recruitment/interviews/${interviewId}/upload/abort`,
      { upload_id: uploadId },
    );
    const storageFailed =
      err instanceof UploadError ||
      (err instanceof ApiError && err.status === 503);
    if (storageFailed && res?.status === "expired") {
      return new UploadError("sessionExpired", "Upload session expired");
    }
  } catch {
    /* orphan cleanup job covers the rest */
  }
  return err;
}

export interface UploadMediaOptions {
  autoProcess?: boolean;
  onProgress?: (fraction: number) => void;
}

/**
 * Upload one media/transcript file to an existing interview and finalize
 * it. Aborts the S3 multipart on failure so no orphan parts survive.
 */
export async function uploadInterviewMedia(
  interviewId: string,
  file: File,
  { autoProcess = false, onProgress }: UploadMediaOptions = {},
): Promise<Interview> {
  const kind = detectKind(file);
  if (kind === null) {
    throw new Error(`Unsupported file type: ${file.name}`);
  }
  const limit = kind === "text_transcript" ? TRANSCRIPT_MAX_BYTES : MEDIA_MAX_BYTES;
  if (file.size > limit) {
    throw new Error(
      `${file.name} is larger than ${Math.floor(limit / (1024 * 1024))} MB`,
    );
  }

  const mimeType = effectiveMime(file);
  const init = await api.post<InitUploadResponse>(
    `/recruitment/interviews/${interviewId}/upload/init`,
    {
      filename: file.name,
      mime_type: mimeType,
      size_bytes: file.size,
      // HRP-385: send the real kind. Claiming "audio" for a pdf/txt made
      // the backend's MIME/kind cross-check reject the upload with 422.
      kind,
    },
  );

  const parts: Array<{ part_number: number; etag: string }> = [];
  try {
    for (let n = 1; n <= init.total_parts; n++) {
      const start = (n - 1) * init.part_size;
      const end = Math.min(start + init.part_size, file.size);
      const partUrl = await api.post<PartUrlResponse>(
        `/recruitment/interviews/${interviewId}/upload/part-url`,
        { upload_id: init.upload_id, part_number: n },
      );
      const etag = await putChunk(partUrl.url, file.slice(start, end));
      parts.push({ part_number: n, etag });
      onProgress?.(end / file.size);
    }
    const query = `kind=${kind}&filename=${encodeURIComponent(
      file.name,
    )}&mime_type=${encodeURIComponent(mimeType)}`;
    return await api.post<Interview>(
      `/recruitment/interviews/${interviewId}/upload/complete?${query}`,
      {
        upload_id: init.upload_id,
        parts,
        // HRP-1031: a text transcript skips only the transcribe hop of the
        // chain; with the box ticked the backend still runs the analysis.
        auto_process: autoProcess,
      },
    );
  } catch (err) {
    throw await abortFailedUpload(interviewId, init.upload_id, err);
  }
}

/** What the media block of the interview page shows (HRP-1085). */
export type InterviewMediaBlock =
  | "upload" // nothing yet: the upload zone and "Paste text"
  | "transcript" // a transcript is in: pasted text, or a pdf/txt still linking
  | "loading" // a recording whose link is on its way
  | "unavailable" // the link could not be issued
  | "media"; // the player, or the transcript file viewer

/**
 * HRP-1085: pasted text is a transcript like an uploaded pdf/txt, only
 * without a file, so it ends the upload stage too (and locks the Type).
 * A transcript never waits on "Fetching recording link…": the text is
 * already on the page, the file link only adds the viewer.
 */
export function interviewMediaBlock(
  interview: Pick<
    Interview,
    | "type"
    | "audio_file_id"
    | "video_file_id"
    | "transcript_file_id"
    | "transcription_status"
  >,
  hasMediaLink: boolean,
  mediaLinkFailed: boolean,
): InterviewMediaBlock {
  const recording = Boolean(interview.audio_file_id || interview.video_file_id);
  const pasted =
    interview.type === "text_transcript" &&
    !interview.transcript_file_id &&
    interview.transcription_status === "completed";
  if (!recording && !interview.transcript_file_id && !pasted) return "upload";
  if (!recording && (pasted || !hasMediaLink)) return "transcript";
  if (hasMediaLink) return "media";
  return mediaLinkFailed ? "unavailable" : "loading";
}
