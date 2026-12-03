/**
 * "Restore from a file" — shared by Admin → Data backups → File backup and
 * Admin → Danger zone → Reset centre.
 *
 * Nov 2026 — only PASSWORD-LOCKED files (.slcbak) can be restored. The phone
 * never decrypts or parses the file: it uploads the locked bytes in 2 MB
 * pieces, the server checks the password and every encrypted segment, shows
 * a preview, and replays it behind the Danger PIN. No file-size limit on the
 * phone any more, because nothing is held in memory.
 */
import React, { useCallback, useState } from "react";
import {
  View, Text, StyleSheet, TouchableOpacity, ActivityIndicator,
  TextInput, Platform,
} from "react-native";
import { Feather } from "@expo/vector-icons";
import * as DocumentPicker from "expo-document-picker";
import * as FileSystem from "expo-file-system/legacy";

import { api, formatApiError, friendlyError } from "./api";
import { colors, radii } from "./theme";
import { notify } from "./notify";

type Picked = { uri: string; name: string; size: number; file?: any };
type Preview = {
  scope?: string; exported_at?: string; result?: string; total_documents: number;
  account?: { id?: string; email?: string; name?: string };
  collections: { name: string; count: number }[];
};

const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));

function bytesToB64(buf: ArrayBuffer): string {
  const b = new Uint8Array(buf);
  let s = "";
  for (let i = 0; i < b.length; i += 0x8000) s += String.fromCharCode(...b.subarray(i, i + 0x8000));
  // @ts-ignore — btoa exists on web
  return btoa(s);
}

async function readPiece(f: Picked, start: number, length: number): Promise<string> {
  if (Platform.OS === "web") {
    const blob = f.file ?? (await (await fetch(f.uri)).blob());
    return bytesToB64(await blob.slice(start, start + length).arrayBuffer());
  }
  return FileSystem.readAsStringAsync(f.uri, {
    encoding: FileSystem.EncodingType.Base64, position: start, length,
  } as any);
}

async function poll(id: string, until: string[], onTick?: (j: any) => void): Promise<any> {
  // ~60 min ceiling so a lost job never spins for ever.
  for (let i = 0; i < 2400; i++) {
    await sleep(1500);
    try {
      const { data } = await api.get<any>(`/admin/backup/restore-file/${id}`);
      onTick?.(data);
      if (until.includes(data.status)) return data;
    } catch { /* network blip — keep polling */ }
  }
  throw new Error("The server stopped reporting progress. Check the result in a minute and try again if needed.");
}

export function BackupRestoreCard({ onDone }: { onDone?: () => void }) {
  const [file, setFile] = useState<Picked | null>(null);
  const [password, setPassword] = useState("");
  const [uploadId, setUploadId] = useState("");
  const [preview, setPreview] = useState<Preview | null>(null);
  const [mode, setMode] = useState<"merge" | "wipe">("merge");
  // WEB-V2-003 — keep today's categories & legal pages (default ON).
  const [keepCurrent, setKeepCurrent] = useState(true);
  const [pin, setPin] = useState("");
  const [busy, setBusy] = useState(false);
  const [progress, setProgress] = useState("");
  const [result, setResult] = useState("");

  const reset = () => { setFile(null); setPassword(""); setUploadId(""); setPreview(null); setPin(""); setKeepCurrent(true); setMode("merge"); };

  const onPick = useCallback(async () => {
    setResult("");
    try {
      const res = await DocumentPicker.getDocumentAsync({ type: "*/*", copyToCacheDirectory: true, multiple: false });
      if (res.canceled) return;
      const a: any = res.assets?.[0];
      if (!a) return;
      let size = Number(a.size || a.file?.size || 0);
      if (!size && Platform.OS !== "web") {
        const info: any = await FileSystem.getInfoAsync(a.uri, { size: true } as any);
        size = Number(info?.size || 0);
      }
      if (!size) throw new Error("The file is empty.");
      reset();
      setFile({ uri: a.uri, name: a.name || "backup", size, file: a.file });
    } catch (e: any) {
      notify("Couldn't open the file", friendlyError(e, "Pick a .slcbak backup file."));
    }
  }, []);

  const onCheck = useCallback(async () => {
    if (!file) return;
    if (password.length < 8) { notify("Password needed", "Enter the password this backup was locked with."); return; }
    setBusy(true); setResult(""); setPreview(null);
    try {
      let id = uploadId;
      if (!id) {
        const { data } = await api.post<any>("/admin/backup/restore-file/start", { size: file.size });
        id = data.upload_id;
        const piece = Number(data.piece_bytes);
        const total = Math.ceil(file.size / piece);
        for (let seq = 0; seq < total; seq++) {
          setProgress(`Uploading the locked file… ${seq + 1}/${total}`);
          const b64 = await readPiece(file, seq * piece, Math.min(piece, file.size - seq * piece));
          let tries = 0;
          for (;;) {
            try { await api.post(`/admin/backup/restore-file/${id}/chunk`, { seq, data: b64 }); break; } catch (e: any) {
              if (e?.response?.status || ++tries >= 3) throw e;
              await sleep(1500 * tries);
            }
          }
        }
        setUploadId(id);
      }
      setProgress("Checking the password and every part of the file…");
      await api.post(`/admin/backup/restore-file/${id}/check`, { password });
      const j = await poll(id, ["checked", "check_failed"]);
      if (j.status !== "checked") throw new Error(j.error || "The file could not be checked.");
      setPreview(j.preview);
    } catch (e) {
      notify("Couldn't open this backup", formatApiError(e));
    } finally { setBusy(false); setProgress(""); }
  }, [file, password, uploadId]);

  const accountScoped = preview?.scope === "account";

  const doRestore = useCallback(async () => {
    if (!uploadId) return;
    setBusy(true); setResult(""); setProgress("Starting the restore…");
    try {
      await api.post(`/admin/backup/restore-file/${uploadId}/apply`, { password, danger_pin: pin, mode, keep_current: keepCurrent });
      const j = await poll(uploadId, ["done", "done_with_errors", "failed"], (d) => {
        const p = d.progress || {};
        setProgress(`Restoring… ${p.collections_done || 0}/${preview?.collections.length || "?"} tables${p.collection ? ` · ${p.collection}` : ""}`);
      });
      const lines = Object.entries(j.summary || {}).filter(([, n]) => Number(n) > 0).map(([n, c]) => `${n}: ${c}`);
      const failed = Object.entries(j.failed || {}).map(([n, err]) => `⚠️ ${n}: ${err}`);
      if (j.status === "failed") throw new Error(j.error || "Restore failed");
      setResult(`${j.status === "done" ? "✅ Restore complete" : "⚠️ Restore finished with errors"} (${j.mode === "wipe" ? "wiped & replaced" : "merged"}).\n${[...failed, ...lines].join("\n")}`);
      reset();
      onDone?.();
    } catch (e) {
      notify("Restore failed", formatApiError(e));
    } finally { setBusy(false); setProgress(""); }
  }, [uploadId, password, pin, mode, keepCurrent, preview, onDone]);

  const confirmRestore = useCallback(() => {
    if (!preview) return;
    if (!/^[0-9]{6}$/.test(pin)) { notify("Danger PIN required", "Enter your 6-digit Danger PIN to confirm."); return; }
    const total = preview.total_documents.toLocaleString("en-IN");
    notify(
      accountScoped ? "Restore this account?" : mode === "wipe" ? "Wipe and replace everything?" : "Merge this backup in?",
      accountScoped
        ? `${total} records belonging to ${preview.account?.email || preview.account?.name || "this account"} are added back or updated. Nobody else's data is touched.`
        : mode === "wipe"
          ? `Every record in the tables in this file is deleted first, then ${total} records are restored. This cannot be undone.`
          : `${total} records are added or updated by id. Existing records not in the file are left alone.`,
      [
        { text: "Cancel", style: "cancel" },
        { text: accountScoped ? "Restore account" : mode === "wipe" ? "Wipe & restore" : "Merge",
          style: !accountScoped && mode === "wipe" ? "destructive" : "default", onPress: doRestore },
      ],
    );
  }, [preview, pin, mode, accountScoped, doRestore]);

  return (
    <View style={styles.card}>
      <View style={styles.cardHead}>
        <Feather name="upload-cloud" size={18} color={colors.primary} />
        <Text style={styles.cardTitle}>Restore from a locked file</Text>
      </View>
      <Text style={styles.cardBody}>
        Only password-locked backups (.slcbak) can be restored. Wallet balances and
        history come back exactly as they are in the file — nothing is recalculated
        and no payouts are re-triggered.
      </Text>
      <TouchableOpacity onPress={onPick} disabled={busy} style={[styles.secondaryBtn, busy && { opacity: 0.5 }]} testID="appbackup-pick">
        <Feather name="file-plus" size={16} color={colors.primary} />
        <Text style={styles.secondaryBtnText}>{file ? "Choose a different file" : "Choose backup file"}</Text>
      </TouchableOpacity>

      {file && !preview ? (
        <View style={styles.pickedBox} testID="appbackup-picked">
          <Text style={styles.pickedTitle}>{file.name}</Text>
          <Text style={styles.pickedMeta}>{(file.size / 1048576).toFixed(1)} MB</Text>
          <Text style={styles.fieldLabel}>BACKUP PASSWORD</Text>
          <TextInput
            value={password} onChangeText={setPassword} secureTextEntry autoCapitalize="none" autoCorrect={false}
            placeholder="The password used to lock this file" placeholderTextColor={colors.textMuted}
            style={styles.textInput} testID="appbackup-password"
          />
          <TouchableOpacity onPress={onCheck} disabled={busy} style={[styles.primaryBtn, busy && { opacity: 0.5 }]} testID="appbackup-check">
            {busy ? <ActivityIndicator color="#fff" size="small" /> : <Feather name="unlock" size={16} color="#fff" />}
            <Text style={styles.primaryBtnText}>Unlock & check file</Text>
          </TouchableOpacity>
        </View>
      ) : null}

      {preview ? (
        <View style={styles.pickedBox} testID="appbackup-preview">
          <Text style={styles.pickedTitle}>
            {preview.total_documents.toLocaleString("en-IN")} {preview.total_documents === 1 ? "record" : "records"} in this file
          </Text>
          <Text style={styles.pickedMeta}>
            {accountScoped ? `One account / shop · ${preview.account?.email || preview.account?.name || "unknown"}` : "Full app backup"}
            {preview.exported_at ? ` · taken ${new Date(preview.exported_at).toLocaleString()}` : ""}
            {preview.result && preview.result !== "SUCCESS" ? ` · ⚠️ ${preview.result} backup` : " · ✅ verified"}
          </Text>
          <View style={styles.chipsWrap}>
            {preview.collections.filter((c) => c.count > 0).map((c) => (
              <View key={c.name} style={styles.chip}>
                <Text style={styles.chipName}>{c.name}</Text>
                <Text style={styles.chipCount}>{c.count.toLocaleString("en-IN")}</Text>
              </View>
            ))}
          </View>

          {accountScoped ? (
            <Text style={styles.scopeNote}>
              Account backups always MERGE with what&apos;s live now, so restoring one
              customer or one shop can never wipe anybody else.
            </Text>
          ) : (
            <>
              <Text style={styles.fieldLabel}>HOW SHOULD IT APPLY?</Text>
              <View style={styles.modeRow}>
                <TouchableOpacity onPress={() => setMode("merge")} style={[styles.modeBtn, mode === "merge" && styles.modeBtnActive]} testID="appbackup-mode-merge">
                  <Feather name="plus-circle" size={15} color={mode === "merge" ? colors.primary : colors.textMuted} />
                  <Text style={[styles.modeBtnTitle, mode !== "merge" && { color: colors.textMuted }]}>Merge</Text>
                  <Text style={styles.modeBtnHint}>Add / update by id, keep the rest</Text>
                </TouchableOpacity>
                <TouchableOpacity onPress={() => setMode("wipe")} style={[styles.modeBtn, mode === "wipe" && styles.modeBtnDanger]} testID="appbackup-mode-wipe">
                  <Feather name="refresh-cw" size={15} color={mode === "wipe" ? "#B3261E" : colors.textMuted} />
                  <Text style={[styles.modeBtnTitle, { color: mode === "wipe" ? "#B3261E" : colors.textMuted }]}>Wipe & replace</Text>
                  <Text style={styles.modeBtnHint}>Delete current data, then restore</Text>
                </TouchableOpacity>
              </View>
            </>
          )}

          <TouchableOpacity onPress={() => setKeepCurrent((v) => !v)} style={styles.keepRow} testID="appbackup-keep-current">
            <Feather name={keepCurrent ? "check-square" : "square"} size={18} color={keepCurrent ? colors.primary : colors.textMuted} />
            <View style={{ flex: 1 }}>
              <Text style={styles.modeBtnTitle}>Keep today&apos;s categories &amp; legal pages</Text>
              <Text style={styles.modeBtnHint}>
                {keepCurrent ? "Your current service/shop categories (with their images) and published legal pages stay exactly as they are."
                  : "The backup's older categories and legal pages will replace today's."}
              </Text>
            </View>
          </TouchableOpacity>

          <Text style={styles.fieldLabel}>6-DIGIT DANGER PIN</Text>
          <TextInput
            value={pin}
            onChangeText={(v) => setPin(v.replace(/[^0-9]/g, "").slice(0, 6))}
            secureTextEntry keyboardType="number-pad" maxLength={6}
            placeholder="••••••" placeholderTextColor={colors.textMuted}
            style={styles.pinInput} testID="appbackup-pin"
          />
          <TouchableOpacity
            onPress={confirmRestore} disabled={busy}
            style={[styles.primaryBtn, !accountScoped && mode === "wipe" && { backgroundColor: "#B3261E" }, busy && { opacity: 0.5 }]}
            testID="appbackup-restore"
          >
            {busy ? <ActivityIndicator color="#fff" size="small" /> : <Feather name="rotate-ccw" size={16} color="#fff" />}
            <Text style={styles.primaryBtnText}>
              {accountScoped ? "Restore this account" : mode === "wipe" ? "Wipe & restore" : "Merge into app"}
            </Text>
          </TouchableOpacity>
        </View>
      ) : null}

      {busy ? (
        <View style={styles.progressRow}>
          <ActivityIndicator color={colors.primary} size="small" />
          <Text style={styles.progressText}>{progress}</Text>
        </View>
      ) : null}
      {result ? (
        <View style={styles.resultBox} testID="appbackup-restore-result">
          <Text style={styles.resultText}>{result}</Text>
        </View>
      ) : null}
    </View>
  );
}

const styles = StyleSheet.create({
  keepRow: { flexDirection: "row", gap: 10, alignItems: "flex-start", padding: 12, borderRadius: 12, borderWidth: 1,
    borderColor: colors.border, marginTop: 12, minHeight: 48 },
  card: {
    backgroundColor: colors.surface, borderRadius: radii.card, borderWidth: 1,
    borderColor: colors.border, padding: 14, marginBottom: 14,
  },
  cardHead: { flexDirection: "row", alignItems: "center", gap: 8, marginBottom: 6 },
  cardTitle: { fontSize: 15, fontWeight: "800", color: colors.textMain },
  cardBody: { fontSize: 12.5, color: colors.textMuted, lineHeight: 18, marginBottom: 12 },
  chipsWrap: { flexDirection: "row", flexWrap: "wrap", gap: 6, marginBottom: 12 },
  chip: {
    flexDirection: "row", alignItems: "center", gap: 5,
    backgroundColor: colors.surface, paddingHorizontal: 8, paddingVertical: 4, borderRadius: 6,
  },
  chipName: { fontSize: 10, color: colors.textMuted },
  chipCount: { fontSize: 11, fontWeight: "800", color: colors.textMain },
  primaryBtn: {
    flexDirection: "row", alignItems: "center", justifyContent: "center", gap: 8,
    backgroundColor: colors.primary, borderRadius: radii.button, minHeight: 46,
  },
  primaryBtnText: { color: "#fff", fontWeight: "800", fontSize: 14 },
  secondaryBtn: {
    flexDirection: "row", alignItems: "center", justifyContent: "center", gap: 8,
    backgroundColor: colors.surfaceMuted, borderRadius: radii.button, minHeight: 46,
    borderWidth: 1, borderColor: colors.border,
  },
  secondaryBtnText: { color: colors.primary, fontWeight: "800", fontSize: 14 },
  pickedBox: {
    marginTop: 12, padding: 12, borderRadius: radii.card,
    backgroundColor: colors.surfaceMuted, borderWidth: 1, borderColor: colors.border,
  },
  pickedTitle: { fontSize: 14, fontWeight: "800", color: colors.textMain },
  pickedMeta: { fontSize: 11.5, color: colors.textMuted, marginTop: 2, marginBottom: 8 },
  scopeNote: { fontSize: 11.5, color: colors.textMuted, lineHeight: 17, marginBottom: 4 },
  fieldLabel: { fontSize: 10.5, color: colors.textMuted, fontWeight: "800", letterSpacing: 1, marginTop: 6, marginBottom: 6 },
  modeRow: { flexDirection: "row", gap: 10, marginBottom: 4 },
  modeBtn: {
    flex: 1, alignItems: "center", gap: 2, paddingVertical: 12, paddingHorizontal: 8,
    backgroundColor: colors.surface, borderRadius: radii.card,
    borderWidth: 1, borderColor: colors.border, minHeight: 48,
  },
  modeBtnActive: { borderColor: colors.primary, backgroundColor: colors.brand100 },
  modeBtnDanger: { borderColor: "#B3261E", backgroundColor: "#FCE9E5" },
  modeBtnTitle: { fontSize: 12.5, fontWeight: "800", color: colors.primary, textAlign: "center" },
  modeBtnHint: { fontSize: 10, color: colors.textMuted, textAlign: "center" },
  textInput: {
    backgroundColor: colors.surface, borderRadius: radii.input, borderWidth: 1, borderColor: colors.border,
    paddingHorizontal: 12, minHeight: 46, color: colors.textMain, marginBottom: 12,
  },
  pinInput: {
    backgroundColor: colors.surface, borderRadius: radii.input, borderWidth: 1, borderColor: colors.border,
    paddingVertical: 14, textAlign: "center", letterSpacing: 8, fontWeight: "800",
    fontSize: 20, color: colors.textMain, marginBottom: 12,
  },
  progressRow: { flexDirection: "row", alignItems: "center", gap: 8, paddingVertical: 8 },
  progressText: { fontSize: 12.5, color: colors.textMuted },
  resultBox: {
    marginTop: 10, padding: 12, borderRadius: radii.card, backgroundColor: colors.brand100,
    borderWidth: 1, borderColor: colors.border,
  },
  resultText: { fontSize: 12.5, color: colors.textMain, lineHeight: 19 },
});
