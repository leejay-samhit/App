/** Image library → Overview: summary cards + background jobs. */
import React, { useCallback, useEffect, useState } from "react";
import { ActivityIndicator, StyleSheet, Text, TouchableOpacity, View } from "react-native";
import { Feather } from "@expo/vector-icons";
import { api, formatApiError } from "../api";
import { colors, spacing } from "../theme";
import { fmtBytes, num, ui } from "./ui";
import { RegistrationPanel } from "./registration-panel";
import { HealthCard } from "./health-card";

type Card = { k: string; label: string; value: string; hint: string; icon: any; tone?: string };

export function OverviewTab({ onOpenReview }: { onOpenReview: () => void }) {
  const [d, setD] = useState<any>(null);
  const [err, setErr] = useState("");

  const load = useCallback(async () => {
    try {
      const o = await api.get("/admin/image-library/overview");
      setD(o.data); setErr("");
    } catch (e) { setErr(formatApiError(e)); }
  }, []);
  useEffect(() => { load(); }, [load]);

  if (err) return (
    <View style={ui.card}>
      <Text style={[ui.body, { color: colors.error }]} testID="ov-error">Could not load the live figures — nothing below is shown as zero. {err}</Text>
      <TouchableOpacity onPress={load} style={[ui.btnGhost, { marginTop: 10 }]} testID="ov-retry"><Text style={ui.btnGhostText}>Try again</Text></TouchableOpacity>
    </View>
  );
  if (!d) return <ActivityIndicator color={colors.primary} style={{ marginTop: 40 }} />;
  const pending = d.by_status?.pending_review || 0;
  const saved = d.compression_saved_bytes || 0;
  const pct = d.original_bytes ? Math.round((saved / d.original_bytes) * 100) : 0;
  const cards: Card[] = [
    { k: "unique", label: "Unique photos", value: num(d.unique_images), hint: `Live photos · ${num(d.all_records)} records incl. rejected/removed`, icon: "image" },
    { k: "files", label: "Stored files", value: num(d.stored_files), hint: `${fmtBytes(d.physical_bytes)} on disk`, icon: "hard-drive" },
    { k: "over", label: `Over ${fmtBytes(d.target_bytes)}`, value: num(d.files_over_target), hint: `${num(d.size_exceptions)} shrunk but still large (very detailed) · ${num(d.quality_exceptions)} left as-is to protect quality`, icon: "maximize-2", tone: d.files_over_target ? "#B26A00" : undefined },
    { k: "merged", label: "Duplicates merged", value: num(d.merges_done), hint: "Undo possible for 7 days", icon: "git-merge" },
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
    { k: "unreg", label: "Unregistered photos", value: num(d.unregistered_files), hint: "Stored files without a library record", icon: "help-circle", tone: d.unregistered_files ? "#B26A00" : undefined },
    { k: "unused", label: "Not used by products", value: num(d.not_used_by_products), hint: "Registered photos no product shows", icon: "slash" },
  ];
  const reg = d.registration;
  const partial = d.unregistered_files > 0 && (!reg || reg.status !== "completed");
  return (
    <View>
      {pending ? (
        <TouchableOpacity style={[ui.card, st.banner]} onPress={onOpenReview} testID="ov-review-banner">
          <Feather name="eye" size={18} color="#B26A00" />
          <Text style={[ui.strong, { flex: 1 }]}>{num(pending)} look-alike {pending === 1 ? "photo needs" : "photos need"} a decision</Text>
          <Feather name="chevron-right" size={18} color={colors.textMuted} />
        </TouchableOpacity>
      ) : null}
      {partial ? (
        <View style={[ui.card, st.banner]} testID="ov-partial-banner">
          <Feather name="info" size={18} color="#B26A00" />
          <Text style={[ui.body, { flex: 1 }]}>
            Counts cover registered photos only — {num(d.unregistered_files)} stored photos are not registered yet, so the numbers above are incomplete.
          </Text>
        </View>
      ) : null}
      <Text style={[ui.body, { marginBottom: 8 }]} testID="ov-generated">Live figures · updated {new Date(d.generated_at * 1000).toLocaleTimeString()}</Text>
      <View style={st.grid}>
        {cards.map((c) => (
          <View key={c.k} style={st.stat} testID={`ov-${c.k}`}>
            <View style={ui.row}><Feather name={c.icon} size={14} color={c.tone || colors.primary} /><Text style={st.label} numberOfLines={1}>{c.label}</Text></View>
            <Text style={[st.value, c.tone ? { color: c.tone } : null]} numberOfLines={1}>{c.value}</Text>
            <Text style={st.hint} numberOfLines={2}>{c.hint}</Text>
          </View>
        ))}
      </View>
      <HealthCard />
      <RegistrationPanel onChanged={load} />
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
