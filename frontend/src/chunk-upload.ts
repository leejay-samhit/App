/**
 * Read a picked file in pieces and send each as base64 — the phone never
 * holds the whole file in memory, and a failed piece is simply resent.
 */
import { Platform } from "react-native";
import * as FileSystem from "expo-file-system/legacy";

export type PickedFile = { uri: string; name: string; size: number; file?: any };

function bytesToB64(buf: ArrayBuffer): string {
  const b = new Uint8Array(buf);
  let s = "";
  for (let i = 0; i < b.length; i += 0x8000) s += String.fromCharCode(...b.subarray(i, i + 0x8000));
  // @ts-ignore — btoa exists on web
  return btoa(s);
}

export async function readPiece(f: PickedFile, start: number, length: number): Promise<string> {
  if (Platform.OS === "web") {
    const blob = f.file ?? (await (await fetch(f.uri)).blob());
    return bytesToB64(await blob.slice(start, start + length).arrayBuffer());
  }
  return FileSystem.readAsStringAsync(f.uri, {
    encoding: FileSystem.EncodingType.Base64, position: start, length,
  } as any);
}

export async function fileSize(asset: any): Promise<number> {
  let size = Number(asset?.size || asset?.file?.size || 0);
  if (!size && Platform.OS !== "web") {
    const info: any = await FileSystem.getInfoAsync(asset.uri, { size: true } as any);
    size = Number(info?.size || 0);
  }
  return size;
}

/** Send every piece with retries; `skip` = pieces the server already has. */
export async function sendPieces(
  f: PickedFile, piece: number, post: (seq: number, data: string) => Promise<unknown>,
  onProgress: (done: number, total: number) => void, skip: number[] = [],
): Promise<void> {
  const total = Math.ceil(f.size / piece);
  for (let seq = 0; seq < total; seq++) {
    if (!skip.includes(seq)) {
      const data = await readPiece(f, seq * piece, Math.min(piece, f.size - seq * piece));
      for (let tries = 1; ; tries++) {
        try { await post(seq, data); break; } catch (e: any) {
          if (e?.response?.status || tries >= 3) throw e;
          await new Promise((r) => setTimeout(r, 1500 * tries));
        }
      }
    }
    onProgress(seq + 1, total);
  }
}
