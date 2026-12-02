/**
 * uploadForm — the ONE way to upload a file from the app (images, audio, docs).
 *
 * Native: React Native's `{ uri, name, type }` FormData parts throw
 * "Unsupported FormDataPart implementation" under the native global fetch
 * (expo/fetch), so the file is read into a real Blob with expo/fetch first.
 * Web: the picked URI (blob:/data:) is fetched into a Blob too.
 * Never set Content-Type yourself — the boundary is added automatically.
 */
import { Platform } from "react-native";
import { api } from "../api";

export async function uploadForm<T = any>(
  path: string,
  fileUri: string,
  opts: { field?: string; name?: string; type?: string; extra?: Record<string, string>; onProgress?: (pct: number) => void } = {},
): Promise<T> {
  let blob: Blob;
  if (Platform.OS === "web") {
    blob = await (await fetch(fileUri)).blob();
  } else {
    const { fetch: expoFetch } = await import("expo/fetch");
    blob = await (await expoFetch(fileUri)).blob();
  }
  const form = new FormData();
  form.append(opts.field || "file", blob as any, opts.name || "upload.jpg");
  for (const [k, v] of Object.entries(opts.extra || {})) form.append(k, v);
  const { data } = await api.post<T>(path, form, {
    headers: { "Content-Type": undefined as any },
    onUploadProgress: (e) => { if (opts.onProgress && e.total) opts.onProgress(Math.round((e.loaded / e.total) * 100)); },
  });
  return data;
}
