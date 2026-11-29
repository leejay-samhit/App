/**
 * Whole App Reset progress (Nov 2026). The reset runs as a server job; this
 * card polls it and only says COMPLETE after the server's final count check
 * passed. Interrupted / partial resets can be resumed with the Danger PIN.
 */
import React, { useCallback, useEffect, useRef, useState } from "react";
import { ActivityIndicator, StyleSheet, Text, TextInput, TouchableOpacity, View } from "react-native";
import { api, formatApiError } from "./api";
import { colors, radii, spacing } from "./theme";
import { notify } from "./notify";

const LABEL: Record<string, { t: string; c: string }> = {
  running: { t: "RUNNING", c: colors.primary },
  completed: { t: "COMPLETE — verified", c: colors.success },
  partially_completed: { t: "PARTIALLY COMPLETED", c: colors.warning },
  interrupted: { t: "INTERRUPTED", c: colors.warning },
  failed: { t: "FAILED", c: colors.error },
};

const n = (x?: number) => (x || 0).toLocaleString("en-IN");

export function ResetProgress({ jobId, onFinished }: { jobId?: string | null; onFinished?: () => void }) {
  const [job, setJob] = useState<any>(null);
  const [pin, setPin] = useState("");
  const [busy, setBusy] = useState(false);
  const timer = useRef<any>(null);
  const finished = useRef(false);

  const load = useCallback(async () => {
    try {
      const { data } = await api.get(jobId ? `/admin/system/reset-jobs/${jobId}` : "/admin/system/reset-jobs/latest");
      setJob(data.job);
      if (data.job && data.job.status !== "running" && !finished.current) { finished.current = true; onFinished?.(); }
      return data.job;
    } catch { return null; }
  }, [jobId, onFinished]);

  useEffect(() => {
    finished.current = false;
    load();
    timer.current = setInterval(async () => {
      const j = await load();
      if (j && j.status !== "running") clearInterval(timer.current);
    }, 1500);
    return () => clearInterval(timer.current);
  }, [load]);

  const resume = async () => {
    if (!/^[0-9]{6}$/.test(pin)) { notify("Danger PIN required", "Enter your 6-digit Danger PIN to resume."); return; }
    setBusy(true);
    try {
      await api.post(`/admin/system/reset-jobs/${job.id}/resume`, { danger_pin: pin });
      setPin(""); finished.current = false;
      clearInterval(timer.current);
      timer.current = setInterval(async () => { const j = await load(); if (j && j.status !== "running") clearInterval(timer.current); }, 1500);
      load();
    } catch (e) { notify("Couldn't resume", formatApiError(e)); } finally { setBusy(false); }
  };

  if (!job) return null;
  const st = LABEL[job.status] || LABEL.failed;
  const disc = job.records_discovered || 0;
  const pct = disc ? Math.min(100, Math.round(((job.records_deleted || 0) / disc) * 100)) : 100;
  const img = job.collections?.product_image_files;
  const v = job.verification;
  return (
    <View style={s.box} testID="reset-progress">
      <View style={s.row}>
        {job.status === "running" ? <ActivityIndicator size="small" color={colors.primary} /> : null}
        <Text style={[s.title, { color: st.c }]} testID="reset-progress-status">Whole app reset · {st.t}</Text>
      </View>
      <Text style={s.line}>Started {new Date(job.started_at * 1000).toLocaleString()} · backup {job.backup_skipped ? "skipped by admin" : "downloaded and checked"}</Text>
      <View style={s.bar}><View style={[s.fill, { width: `${pct}%` }]} /></View>
      <Text style={s.line}>{n(job.records_deleted)} of {n(disc)} records deleted · {n(job.records_remaining)} remaining</Text>
      {job.status === "running" ? <Text style={s.line}>Now: {job.stage === "verifying" ? "final count check" : job.current || "…"}</Text> : null}
      {img ? <Text style={s.line}>Photo files: {n(img.deleted)} of {n(img.discovered)} deleted</Text> : null}
      <Text style={s.line}>Retries: {n(job.retries)}{job.resumes ? ` · resumed ${job.resumes}×` : ""}</Text>
      {v ? (
        <Text style={[s.line, { color: v.passed ? colors.success : colors.error, fontWeight: "800" }]} testID="reset-verification">
          {v.passed ? `✅ Final check passed — ${v.collections_checked} tables are empty, super-admin kept.`
            : `⚠️ Final check failed — still has data: ${Object.entries(v.not_empty || {}).map(([c, k]) => `${c} (${n(k as number)})`).join(", ") || "see errors"}`}
        </Text>
      ) : null}
      {(job.errors || []).slice(-3).map((e: any, i: number) => <Text key={i} style={[s.line, { color: colors.error }]}>• {e.collection}: {e.error}</Text>)}
      {job.last_error && job.status !== "completed" && !(job.errors || []).length ? <Text style={[s.line, { color: colors.error }]}>{job.last_error}</Text> : null}
      {["interrupted", "partially_completed", "failed"].includes(job.status) ? (
        <View style={[s.row, { marginTop: 8 }]}>
          <TextInput value={pin} onChangeText={setPin} placeholder="Danger PIN" placeholderTextColor={colors.textMuted} keyboardType="number-pad"
            secureTextEntry maxLength={6} style={s.input} testID="reset-resume-pin" />
          <TouchableOpacity onPress={resume} disabled={busy} style={[s.btn, busy && { opacity: 0.5 }]} testID="reset-resume">
            <Text style={s.btnText}>{busy ? "Resuming…" : "Resume reset"}</Text>
          </TouchableOpacity>
        </View>
      ) : null}
    </View>
  );
}

const s = StyleSheet.create({
  box: { borderWidth: 1, borderColor: colors.border, borderRadius: radii.card, padding: spacing.md, backgroundColor: colors.surface, gap: 4, marginTop: 12 },
  row: { flexDirection: "row", alignItems: "center", gap: 8 },
  title: { fontSize: 14, fontWeight: "900" },
  line: { fontSize: 12, color: colors.textMuted, lineHeight: 18 },
  bar: { height: 8, borderRadius: 4, backgroundColor: colors.surfaceMuted, overflow: "hidden", marginVertical: 4 },
  fill: { height: 8, backgroundColor: colors.primary },
  input: { flex: 1, minHeight: 44, borderWidth: 1, borderColor: colors.border, borderRadius: radii.input, paddingHorizontal: 12, color: colors.textMain },
  btn: { minHeight: 44, borderRadius: 999, backgroundColor: colors.primary, paddingHorizontal: 16, justifyContent: "center" },
  btnText: { color: "#fff", fontWeight: "800" },
});
