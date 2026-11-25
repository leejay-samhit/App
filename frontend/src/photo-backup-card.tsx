/**
 * Product photo backup — photos are saved as separate locked files ("parts",
 * ~500 MB each) so the main data backup stays small and fast. Each part is
 * restorable from the normal Restore card (always merged, never wiped).
 */
import React, { useCallback, useEffect, useState } from "react";
import { View, Text, StyleSheet, TouchableOpacity, ActivityIndicator } from "react-native";
import { Feather } from "@expo/vector-icons";

import { api, formatApiError } from "./api";
import { colors, radii } from "./theme";
import { notify } from "./notify";
import { downloadPackedBackup } from "./download";
import { BackupPasswordModal } from "./backup-password-modal";

type Plan = { total: number; approx_mb_per_part: number; parts: { part: number; approx_count: number; approx_mb: number }[] };

export function PhotoBackupCard() {
  const [plan, setPlan] = useState<Plan | null>(null);
  const [done, setDone] = useState<number[]>([]);
  const [pending, setPending] = useState<number[] | null>(null);
  const [busy, setBusy] = useState("");

  useEffect(() => {
    api.get<Plan>("/admin/backup/photos/plan").then(({ data }) => setPlan(data)).catch(() => setPlan(null));
  }, []);

  const run = useCallback(async (parts: number[], password: string) => {
    if (!plan) return;
    const stamp = new Date().toISOString().slice(0, 16).replace(/[:T]/g, "-");
    for (const p of parts) {
      try {
        setBusy(`Part ${p}/${plan.parts.length}: starting…`);
        const res = await downloadPackedBackup({
          scope: "photos", part: p, password,
          filename: `slangcart-photos-part${p}of${plan.parts.length}-${stamp}.slcbak`,
          onProgress: (m) => setBusy(`Part ${p}/${plan.parts.length}: ${m}`),
        });
        if (!res.ok) throw new Error("The download did not finish.");
        setDone((d) => (d.includes(p) ? d : [...d, p]));
      } catch (e) {
        notify(`Photo part ${p} failed`, `${formatApiError(e)}\nYou can retry just this part.`);
        break;
      }
    }
    setBusy("");
  }, [plan]);

  if (!plan || !plan.total) return null;
  const left = plan.parts.map((p) => p.part).filter((p) => !done.includes(p));

  return (
    <View style={styles.card} testID="photo-backup-card">
      <View style={styles.head}>
        <Feather name="image" size={18} color={colors.primary} />
        <Text style={styles.title}>Product photos backup</Text>
      </View>
      <Text style={styles.body}>
        {plan.total.toLocaleString("en-IN")} photos are saved separately in {plan.parts.length}{" "}
        locked {plan.parts.length === 1 ? "file" : "files"} (about{" "}
        {plan.parts.reduce((a, p) => a + p.approx_mb, 0).toLocaleString("en-IN")} MB in total), so the main backup stays
        small. Restore each file from the Restore card — photos are added back, nothing is wiped.
      </Text>
      <View style={styles.partsWrap}>
        {plan.parts.map((p) => {
          const ok = done.includes(p.part);
          return (
            <TouchableOpacity
              key={p.part} disabled={!!busy} onPress={() => setPending([p.part])}
              style={[styles.part, ok && styles.partDone, !!busy && { opacity: 0.5 }]} testID={`photo-part-${p.part}`}
            >
              <Feather name={ok ? "check" : "download"} size={13} color={ok ? colors.primary : colors.textMain} />
              <Text style={styles.partText}>Part {p.part} · ~{p.approx_mb} MB</Text>
            </TouchableOpacity>
          );
        })}
      </View>
      {left.length > 1 ? (
        <TouchableOpacity
          disabled={!!busy} onPress={() => setPending(left)}
          style={[styles.btn, !!busy && { opacity: 0.5 }]} testID="photo-download-all"
        >
          <Feather name="download-cloud" size={16} color="#fff" />
          <Text style={styles.btnText}>Download {done.length ? "remaining" : "all"} {left.length} parts</Text>
        </TouchableOpacity>
      ) : null}
      {busy ? (
        <View style={styles.progress}>
          <ActivityIndicator color={colors.primary} size="small" />
          <Text style={styles.progressText}>{busy}</Text>
        </View>
      ) : null}
      <BackupPasswordModal
        visible={!!pending}
        onCancel={() => setPending(null)}
        onSubmit={(pw) => { const parts = pending || []; setPending(null); run(parts, pw); }}
      />
    </View>
  );
}

const styles = StyleSheet.create({
  card: { backgroundColor: colors.surface, borderRadius: radii.card, padding: 16, marginTop: 12, borderWidth: 1, borderColor: colors.border },
  head: { flexDirection: "row", alignItems: "center", gap: 8, marginBottom: 6 },
  title: { fontSize: 15, fontWeight: "800", color: colors.textMain },
  body: { fontSize: 12.5, color: colors.textMuted, lineHeight: 18, marginBottom: 10 },
  partsWrap: { flexDirection: "row", flexWrap: "wrap", gap: 8, marginBottom: 10 },
  part: {
    flexDirection: "row", alignItems: "center", gap: 6, minHeight: 44, paddingHorizontal: 12,
    borderRadius: radii.button, borderWidth: 1, borderColor: colors.border,
  },
  partDone: { borderColor: colors.primary },
  partText: { fontSize: 12.5, fontWeight: "700", color: colors.textMain },
  btn: {
    flexDirection: "row", gap: 8, alignItems: "center", justifyContent: "center", minHeight: 48,
    borderRadius: radii.button, backgroundColor: colors.primary,
  },
  btnText: { color: "#fff", fontWeight: "800" },
  progress: { flexDirection: "row", gap: 8, alignItems: "center", marginTop: 10 },
  progressText: { flex: 1, fontSize: 12, color: colors.textMain },
});
