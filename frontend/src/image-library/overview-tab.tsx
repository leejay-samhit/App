/** Image library → Overview: summary cards + background jobs. */
import React, { useCallback, useEffect, useRef, useState } from "react";
import { ActivityIndicator, StyleSheet, Text, TouchableOpacity, View } from "react-native";
import { Feather } from "@expo/vector-icons";
import { api, formatApiError } from "../api";
import { colors, spacing } from "../theme";
import { notify } from "../notify";
import { fmtBytes, num, ui } from "./ui";

type Card = { k: string; label: string; value: string; hint: string; icon: any; tone?: string };

export function OverviewTab({ onOpenReview }: { onOpenReview: () => void }) {
  const [d, setD] = useState<any>(null);
  const [jobs, setJobs] = useState<any[]>([]);
  const [err, setErr] = useState("");
  const timer = useRef<any>(null);

  const load = useCallback(async () => {
    try {
      const [o, j] = await Promise.all([api.get("/admin/image-library/overview"), api.get("/admin/image-library/jobs")]);
      setD(o.data); setJobs(j.data.jobs || []); setErr("");
      return j.data.jobs || [];
    } catch (e) { setErr(formatApiError(e)); return []; }
  }, []);
  useEffect(() => { load(); return () => clearInterval(timer.current); }, [load]);

  const startBackfill = async () => {
    try {
      await api.post("/admin/image-library/jobs/backfill");
      clearInterval(timer.current);
      timer.current = setInterval(async () => {
        const js = await load();
        if (!js.some((x: any) => x.status === "running")) clearInterval(timer.current);
      }, 2000);
      load();
    } catch (e) { notify("Couldn't start", formatApiError(e)); }
  };

  if (err) return <View style={ui.card}><Text style={ui.body}>{err}</Text></View>;
  if (!d) return <ActivityIndicator color={colors.primary} style={{ marginTop: 40 }} />;
  const pending = d.by_status?.pending_review || 0;
  const saved = d.compression_saved_bytes || 0;
  const pct = d.original_bytes ? Math.round((saved / d.original_bytes) * 100) : 0;
  const cards: Card[] = [
    { k: "unique", label: "Unique photos", value: num(d.unique_images), hint: "One stored file per distinct photo", icon: "image" },
    { k: "urls", label: "Photo links", value: num(d.registered_urls), hint: "Every source link we know", icon: "link" },
    { k: "repeat", label: "Repeated links", value: num(d.repeated_urls), hint: `${num(d.repeated_url_hits)} repeats answered without downloading`, icon: "repeat" },
    { k: "dups", label: "Duplicates prevented", value: num(d.exact_duplicates_prevented), hint: "Same photo under a different link", icon: "copy" },
    { k: "pending", label: "Look-alikes to review", value: num(pending), hint: "Similar to an approved photo", icon: "eye", tone: pending ? "#B26A00" : undefined },
    { k: "approved", label: "Approved", value: num(d.by_status?.approved), hint: "Live in the shop", icon: "check-circle", tone: "#1E7D32" },
    { k: "rejected", label: "Rejected", value: num(d.by_status?.rejected), hint: "Removed after an admin review", icon: "x-circle", tone: "#B3261E" },
    { k: "replace", label: "Need a new photo", value: num(d.needs_replacement_products), hint: "Products waiting for a replacement", icon: "refresh-cw", tone: d.needs_replacement_products ? "#7B3FA0" : undefined },
    { k: "shared", label: "Shared by vendors", value: num(d.shared_across_vendors), hint: "Photos used by 2+ vendors", icon: "users" },
    { k: "new", label: "New photos", value: num(d.new_images_processed), hint: "Processed since the library started", icon: "upload" },
    { k: "saved", label: "Compression savings", value: fmtBytes(saved), hint: pct ? `${pct}% smaller than the originals` : "Originals are kept too", icon: "minimize-2" },
    { k: "failed", label: "Failed photo links", value: num(d.failed_urls), hint: "Could not be fetched or were invalid", icon: "alert-triangle", tone: d.failed_urls ? "#B3261E" : undefined },
  ];
  const running = jobs.find((j) => j.status === "running");
  return (
    <View>
      {pending ? (
        <TouchableOpacity style={[ui.card, st.banner]} onPress={onOpenReview} testID="ov-review-banner">
          <Feather name="eye" size={18} color="#B26A00" />
          <Text style={[ui.strong, { flex: 1 }]}>{num(pending)} look-alike {pending === 1 ? "photo needs" : "photos need"} a decision</Text>
          <Feather name="chevron-right" size={18} color={colors.textMuted} />
        </TouchableOpacity>
      ) : null}
      <View style={st.grid}>
        {cards.map((c) => (
          <View key={c.k} style={st.stat} testID={`ov-${c.k}`}>
            <View style={ui.row}><Feather name={c.icon} size={14} color={c.tone || colors.primary} /><Text style={st.label} numberOfLines={1}>{c.label}</Text></View>
            <Text style={[st.value, c.tone ? { color: c.tone } : null]} numberOfLines={1}>{c.value}</Text>
            <Text style={st.hint} numberOfLines={2}>{c.hint}</Text>
          </View>
        ))}
      </View>
      <View style={ui.card}>
        <Text style={ui.h2}>Background jobs</Text>
        <Text style={ui.body}>
          {d.unregistered_files ? `${num(d.unregistered_files)} stored photos were saved before the library existed. Register them so they get fingerprints, sizes and usage counts (their links do not change).` : "Every stored photo is registered in the library."}
        </Text>
        {jobs.slice(0, 3).map((j) => {
          const p = j.total ? Math.min(100, Math.round((j.processed / j.total) * 100)) : 0;
          return (
            <View key={j.id} style={{ marginTop: 10 }} testID={`job-${j.status}`}>
              <Text style={ui.strong}>Register existing photos · {j.status === "running" ? `${p}%` : j.status}</Text>
              <View style={st.bar}><View style={[st.barFill, { width: `${j.status === "completed" ? 100 : p}%` }]} /></View>
              <Text style={ui.body}>{num(j.processed)} of {num(j.total)} checked · {num(j.new)} registered · {num(j.failed)} failed{j.error ? ` · ${j.error}` : ""}</Text>
            </View>
          );
        })}
        <TouchableOpacity disabled={!!running} onPress={startBackfill} style={[ui.btnGhost, { marginTop: 12 }, running && ui.dim]} testID="ov-backfill">
          <Feather name={running ? "loader" : "refresh-cw"} size={14} color={colors.textMain} />
          <Text style={ui.btnGhostText}>{running ? "Running…" : jobs.some((j) => j.status === "failed") ? "Retry registration" : "Register existing photos"}</Text>
        </TouchableOpacity>
      </View>
    </View>
  );
}

const st = StyleSheet.create({
  grid: { flexDirection: "row", flexWrap: "wrap", gap: spacing.sm, marginBottom: spacing.md },
  stat: { flexGrow: 1, flexBasis: "46%", minWidth: 150, backgroundColor: colors.surface, borderWidth: 1, borderColor: colors.border, borderRadius: 16, padding: 12 },
  label: { fontSize: 12, color: colors.textMuted, fontWeight: "700", flex: 1 },
  value: { fontSize: 22, fontWeight: "900", color: colors.textMain, marginTop: 4 },
  hint: { fontSize: 11, color: colors.textMuted, marginTop: 2 },
  banner: { flexDirection: "row", alignItems: "center", gap: 10, borderColor: "#B26A00" },
  bar: { height: 8, borderRadius: 4, backgroundColor: colors.surfaceMuted, marginVertical: 6, overflow: "hidden" },
  barFill: { height: 8, backgroundColor: colors.primary },
});
