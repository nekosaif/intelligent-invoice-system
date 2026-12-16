import type { UploadResponse } from "./types";
import { ApiError, apiUrl, redirectToLogin } from "./api";

export const MAX_FILES_PER_REQUEST = 50;
/** Spec §14 default MAX_FILE_MB. The server enforces its configured value; this only saves a wasted upload. */
export const MAX_FILE_BYTES = 500 * 1024 * 1024;

/** What the parser can read. The server still sniffs content and has the final say. */
export const ACCEPTED_EXTENSIONS = ["pdf", "png", "jpg", "jpeg", "tif", "tiff", "webp", "gif", "bmp", "xlsx", "xls", "csv"];
export const ACCEPT_ATTR = ACCEPTED_EXTENSIONS.map((e) => `.${e}`).join(",");

export interface UploadPlan {
  batches: File[][];
  rejected: { file: File; code: "unsupported_type" | "too_large" }[];
}

export function planUpload(files: File[]): UploadPlan {
  const ok: File[] = [];
  const rejected: UploadPlan["rejected"] = [];
  for (const file of files) {
    const dot = file.name.lastIndexOf(".");
    const ext = dot > 0 ? file.name.slice(dot + 1).toLowerCase() : "";
    if (!ACCEPTED_EXTENSIONS.includes(ext)) rejected.push({ file, code: "unsupported_type" });
    else if (file.size > MAX_FILE_BYTES) rejected.push({ file, code: "too_large" });
    else ok.push(file);
  }
  const batches: File[][] = [];
  for (let i = 0; i < ok.length; i += MAX_FILES_PER_REQUEST) batches.push(ok.slice(i, i + MAX_FILES_PER_REQUEST));
  return { batches, rejected };
}

/**
 * Multipart parts go out in order, so bytes sent map onto files by cumulative size.
 * ponytail: multipart headers are ignored, so a file can read 100% a few hundred bytes early.
 */
export function perFileProgress(sizes: number[], loaded: number, total: number): number[] {
  if (loaded >= total) return sizes.map(() => 1);
  let offset = 0;
  return sizes.map((size) => {
    const p = size === 0 ? (loaded > offset ? 1 : 0) : Math.min(1, Math.max(0, (loaded - offset) / size));
    offset += size;
    return p;
  });
}

/** One multipart request for up to 50 files, field name "files", with per-file progress. */
export function uploadBatch(files: File[], onProgress: (perFile: number[]) => void): Promise<UploadResponse> {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    const form = new FormData();
    for (const f of files) form.append("files", f, f.name);
    const sizes = files.map((f) => f.size);
    xhr.open("POST", apiUrl("/files"));
    xhr.withCredentials = true;
    xhr.responseType = "json";
    xhr.upload.onprogress = (e) => { if (e.lengthComputable) onProgress(perFileProgress(sizes, e.loaded, e.total)); };
    xhr.onload = () => {
      if (xhr.status >= 200 && xhr.status < 300) return resolve(xhr.response as UploadResponse);
      if (xhr.status === 401) redirectToLogin();
      const body = (xhr.response ?? {}) as { code?: string; detail?: string };
      const code = body.code ?? (xhr.status === 413 ? "too_large" : xhr.status === 429 ? "rate_limited" : xhr.status === 401 ? "unauthorized" : xhr.status === 403 ? "forbidden" : `http_${xhr.status}`);
      reject(new ApiError(xhr.status, code, body.detail));
    };
    xhr.onerror = () => reject(new ApiError(0, "network"));
    xhr.send(form);
  });
}
