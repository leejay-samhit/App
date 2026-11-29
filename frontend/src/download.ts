import { Platform } from "react-native";
// Use legacy API for cacheDirectory/writeAsStringAsync/EncodingType — still supported in v55.
import * as FileSystem from "expo-file-system/legacy";
import * as Sharing from "expo-sharing";
import { getAuthToken, api, friendlyError } from "./api";
import { notify } from "./notify";

const BASE_URL = process.env.EXPO_PUBLIC_BACKEND_URL;

/**
 * Nov 2026 — pack the backup ON THE SERVER, then download the finished file.
 *
 * Packing a whole-app backup can take many minutes on a large Atlas database;
 * holding the screen open while it streams means a minimized app pauses the
 * download. This helper instead:
 *   1. starts a server-side pack job (POST /admin/backup/file/prepare),
 *   2. polls it until the file is ready (calling `onProgress` along the way),
 *   3. downloads the packed file in seconds.
 * The server keeps packing even if the app is closed — reopening the app and
 * tapping again starts a fresh pack if the old one expired.
 */
export async function downloadPackedBackup(opts: {
  scope: "app" | "account" | "photos";
  /** Photo backup part number (scope "photos"). */
  part?: number;
  userId?: string;
  filename: string;
  /** Locks the file (AES-256); never stored on the server. */
  password: string;
  onProgress?: (msg: string) => void;
  /** Called once with the job id so the screen can offer a Cancel button. */
  onJobStarted?: (jobId: string) => void;
}): Promise<{ ok: boolean; path?: string; bytes?: number; verified?: boolean; warnings?: string[]; result?: string }> {
  const { scope, userId, part, filename, password, onProgress, onJobStarted } = opts;
  const { data: job } = await api.post<any>("/admin/backup/file/prepare", {
    scope,
    user_id: scope === "account" ? userId : undefined,
    part: scope === "photos" ? part : undefined,
    password,
  });
  onJobStarted?.(job.job_id);
  let status: any = null;
  let idle = 0;
  for (let tries = 0; tries < 1800; tries++) { // up to ~60 min of polling
    await new Promise((r) => setTimeout(r, 2000));
    try {
      const { data } = await api.get<any>(`/admin/backup/file/jobs/${job.job_id}`);
      status = data;
      const mb = (Number(data.bytes_written || 0) / 1024 / 1024).toFixed(1);
      const docs = Number(data.docs_written || 0).toLocaleString("en-IN");
      const where = data.current_collection ? ` · ${data.current_collection}` : "";
      const phase = data.phase || (data.status === "packing" ? "RUNNING" : String(data.status || "").toUpperCase());
      onProgress?.(
        `${phase}… ${data.collections_done || 0}/${data.collections_total || "?"} tables` +
          `${where} · ${docs} records · ${mb} MB`,
      );
      if (["ready", "incomplete", "failed", "cancelled"].includes(data.status)) break;
      idle = 0;
    } catch {
      // transient network blip while polling — keep waiting, but don't poll
      // a vanished job forever.
      if (++idle > 30) break;
    }
  }
  if (!status || (status.status !== "ready" && status.status !== "incomplete")) {
    if (status?.status === "cancelled") throw new Error("Backup cancelled.");
    throw new Error(
      status?.error
        ? `${status.error}${status.failed_on ? ` (while packing ${status.failed_on})` : ""}`
        : "The server could not finish the pack. Please try again.",
    );
  }
  const packed = Number(status.bytes_written || 0);
  onProgress?.(`Downloading the packed file… ${(packed / 1048576).toFixed(1)} MB`);
  const res = await downloadServerFile({
    path: `/admin/backup/file/jobs/${job.job_id}/download`,
    filename,
    mimeType: "application/octet-stream",
    onProgress,
  });
  if (res.ok && packed && Number(res.bytes || 0) < packed) {
    throw new Error(
      `Only ${(Number(res.bytes) / 1048576).toFixed(1)} MB of ${(packed / 1048576).toFixed(1)} MB ` +
      "was saved. The file on the server is complete — please download it again.",
    );
  }
  const failedCols: string[] = status.collections_failed || [];
  return {
    ...res,
    result: status.result || "SUCCESS",
    warnings: [
      ...(status.result === "INCOMPLETE"
        ? [`INCOMPLETE backup — ${failedCols.length} table(s) not fully saved: ${failedCols.join(", ")}`]
        : []),
      ...(status.warnings || []),
    ],
  };
}

/** Stop a pack that is taking too long and free the space it used. */
export async function cancelPackedBackup(jobId: string): Promise<void> {
  await api.post(`/admin/backup/file/jobs/${jobId}/cancel`, {});
}

/**
 * Save a LARGE server-generated file (e.g. the full-app backup) without ever
 * holding it in JS memory.
 *
 * The old path fetched every page of every collection, stitched a ~120 MB
 * string in JS and handed it to FileSystem.writeAsStringAsync — which threw
 * `java.lang.OutOfMemoryError: Failed to allocate a 126097912 byte
 * allocation` on Android. Native now streams the response straight to disk
 * via downloadAsync; web lets the browser own the download.
 *
 * `path` is an /api-relative path, e.g. "/admin/backup/file".
 */
export async function downloadServerFile(opts: {
  path: string;
  filename: string;
  mimeType?: string;
  onProgress?: (msg: string) => void;
}): Promise<{ ok: boolean; path?: string; bytes?: number; verified?: boolean }> {
  const { path, filename, mimeType = "application/json", onProgress } = opts;
  const token = await getAuthToken();
  const url = `${BASE_URL}/api${path}`;
  const headers = token ? { Authorization: `Bearer ${token}` } : undefined;

  if (Platform.OS === "web") {
    try {
      const resp = await fetch(url, { headers });
      if (!resp.ok) throw new Error(`Server returned ${resp.status}`);
      const blob = await resp.blob();
      // @ts-ignore — window/document exist on web only
      const href = window.URL.createObjectURL(blob);
      // @ts-ignore
      const a = document.createElement("a");
      a.href = href; a.download = filename; a.style.display = "none";
      // @ts-ignore
      document.body.appendChild(a); a.click();
      // @ts-ignore
      document.body.removeChild(a);
      // @ts-ignore
      setTimeout(() => { try { window.URL.revokeObjectURL(href); } catch {} }, 1500);
      return { ok: true, bytes: blob.size };
    } catch (e: any) {
      notify("Download failed", friendlyError(e, "Could not download the file."));
      return { ok: false };
    }
  }

  // Jun-2027 (BUG-001) — a backup download that stopped midway used to be
  // reported as "Saved". Android drops long downloads when the radio
  // changes or the app is backgrounded, so each attempt is now retried, the
  // saved file is measured against the size the server promised, and a short
  // file is DELETED and reported as a failure instead of being kept.
  const dir = (FileSystem as any).cacheDirectory || (FileSystem as any).documentDirectory;
  if (!dir) {
    notify("Save failed", "No writable storage is available on this device.");
    return { ok: false };
  }
  const dest = `${dir}${filename}`;
  let lastError = "";

  for (let attempt = 0; attempt < 3; attempt++) {
    try {
      if (attempt) {
        onProgress?.(`Connection dropped — retrying (${attempt + 1} of 3)…`);
        await new Promise((r) => setTimeout(r, 1500 * attempt));
      }
      try { await FileSystem.deleteAsync(dest, { idempotent: true }); } catch { /* fresh start */ }
      const res = await FileSystem.downloadAsync(url, dest, { headers });
      if (res.status !== 200) throw new Error(`Server returned ${res.status}`);

      const info: any = await FileSystem.getInfoAsync(dest, { size: true } as any);
      const saved = Number(info?.size || 0);
      if (!saved) throw new Error("The saved file is empty.");
      const promised = Number(
        (res.headers as any)?.["Content-Length"] ?? (res.headers as any)?.["content-length"] ?? 0,
      );
      if (promised && saved < promised) {
        // Short file = the stream was cut. Never keep it, never call it saved.
        try { await FileSystem.deleteAsync(dest, { idempotent: true }); } catch { /* ignore */ }
        throw new Error(
          `Download stopped early — ${(saved / 1048576).toFixed(1)} MB of ` +
          `${(promised / 1048576).toFixed(1)} MB arrived.`,
        );
      }

      if (await Sharing.isAvailableAsync()) {
        await Sharing.shareAsync(dest, { mimeType, dialogTitle: filename });
      } else {
        notify("Saved", `File saved to: ${dest}`);
      }
      return { ok: true, path: dest, bytes: saved, verified: !!promised };
    } catch (e: any) {
      lastError = friendlyError(e, "Could not save the file.");
    }
  }
  notify(
    "Download failed",
    `${lastError}\n\nThe file was not saved. Stay on Wi-Fi with the screen on and try again — ` +
    "the packed backup is still on the server, so a retry is quick.",
  );
  return { ok: false };
}

/**
 * Save a text payload (CSV / JSON / etc.) to the device. On web it triggers a
 * browser download via a blob + anchor click. On native (iOS/Android) it
 * writes to the cache directory and presents the share sheet so the user can
 * save it to Files / Drive / etc.
 */
export async function downloadText(opts: {
  filename: string;
  content: string;
  mimeType?: string;
}): Promise<{ ok: boolean; method: "browser" | "share"; path?: string }> {
  const { filename, content, mimeType = "text/csv" } = opts;

  if (Platform.OS === "web") {
    try {
      // Use the global Blob + URL APIs — these exist in the web preview Metro renders.
      const blob = new Blob([content], { type: `${mimeType};charset=utf-8;` });
      // @ts-ignore — window/document are available on web only
      const url = window.URL.createObjectURL(blob);
      // @ts-ignore
      const a = document.createElement("a");
      a.href = url;
      a.download = filename;
      a.style.display = "none";
      // @ts-ignore
      document.body.appendChild(a);
      a.click();
      // @ts-ignore
      document.body.removeChild(a);
      // Revoke after a tick so Safari/iOS Safari has time to use it.
      setTimeout(() => {
        try {
          // @ts-ignore
          window.URL.revokeObjectURL(url);
        } catch {}
      }, 1500);
      return { ok: true, method: "browser" };
    } catch (e: any) {
      notify("Download failed", friendlyError(e, "Could not start the file download."));
      return { ok: false, method: "browser" };
    }
  }

  // Native: write to cache then open share sheet.
  try {
    const dir = (FileSystem as any).cacheDirectory || (FileSystem as any).documentDirectory;
    if (!dir) throw new Error("No writable directory available");
    const path = `${dir}${filename}`;
    await FileSystem.writeAsStringAsync(path, content, {
      encoding: FileSystem.EncodingType.UTF8,
    });
    const sharingAvailable = await Sharing.isAvailableAsync();
    if (sharingAvailable) {
      await Sharing.shareAsync(path, { mimeType, dialogTitle: filename });
    } else {
      notify("Saved", `File saved to: ${path}`);
    }
    return { ok: true, method: "share", path };
  } catch (e: any) {
    notify("Save failed", friendlyError(e, "Could not save the export."));
    return { ok: false, method: "share" };
  }
}
