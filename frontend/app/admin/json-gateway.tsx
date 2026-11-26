/**
 * Admin → Security centre → JSON Verification Gateway (Nov 2026).
 * Uploaded content is shown as plain text only — nothing is rendered as HTML.
 */
import React, { useCallback, useEffect, useState } from "react";
import { View, Text, StyleSheet, TouchableOpacity, ScrollView, TextInput, ActivityIndicator, RefreshControl } from "react-native";
import { SafeAreaView } from "react-native-safe-area-context";
import { Feather } from "@expo/vector-icons";
import { useRouter } from "expo-router";

import { api, formatApiError } from "../../src/api";
import { colors, radii, spacing } from "../../src/theme";
import { notify } from "../../src/notify";
import { ImportReport } from "../../src/import-report";

const SEARCH_KEYS: [string, string][] = [["vendor", "Vendor name / ID"], ["supplier", "Supplier"], ["import_id", "Import ID"],
  ["product_id", "Product ID"], ["format_id", "Format ID"], ["reason", "Rejection reason"]];

const FILTERS = ["pending_admin_review", "pending_second_approval", "pending_vendor_confirmation", "quarantined", "correction_requested",
  "validation_failed", "queued", "processing", "failed", "completed", "rolled_back", "rejected", "cancelled"];
const CLOSED = new Set(["completed", "rejected", "rolled_back", "cancelled", "failed", "queued", "processing"]);
const mb = (b: number) => (b < 1048576 ? `${Math.max(1, Math.round(b / 1024))} KB` : `${(b / 1048576).toFixed(1)} MB`);

export default function JsonGateway() {
  const router = useRouter();
  const [filter, setFilter] = useState("pending_admin_review");
  const [list, setList] = useState<{ jobs: any[]; by_status: Record<string, number> }>({ jobs: [], by_status: {} });
  const [job, setJob] = useState<any>(null);
  const [password, setPassword] = useState("");
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const [refreshing, setRefreshing] = useState(false);
  const [searchKey, setSearchKey] = useState("vendor");
  const [query, setQuery] = useState("");
  const [moderation, setModeration] = useState("");
  const [found, setFound] = useState<{ jobs: any[]; total: number } | null>(null);

  const load = useCallback(async () => {
    try { const { data } = await api.get<any>("/admin/catalogue/jobs", { params: { status: filter } }); setList(data); }
    catch (e) { notify("Couldn't load", formatApiError(e)); }
  }, [filter]);
  const search = useCallback(async (skip = 0) => {
    if (!query.trim() && !moderation) { setFound(null); return; }
    try {
      const { data } = await api.get<any>("/admin/catalogue/history", { params: {
        ...(query.trim() ? { [searchKey]: query.trim() } : {}), ...(moderation ? { moderation } : {}), skip, limit: 30 } });
      setFound((f) => (skip && f ? { jobs: [...f.jobs, ...data.jobs], total: data.total } : data));
    } catch (e) { notify("Search failed", formatApiError(e)); }
  }, [query, searchKey, moderation]);
  useEffect(() => { load(); }, [load]);

  const openJob = async (id: string) => {
    try { const { data } = await api.get<any>(`/admin/catalogue/jobs/${id}`); setJob(data); setPassword(""); setNote(""); }
    catch (e) { notify("Couldn't load", formatApiError(e)); }
  };

  const act = (action: string) => {
    if (action !== "rollback" && action !== "retry") { run(action); return; }
    const merge = job.mode === "merge";
    notify(action === "retry" ? "Retry failed rows?" : merge ? "Undo this merge?" : "Roll back this Replace?",
      action === "retry" ? "Only rows that hit a technical error are run again."
        : merge ? "Updated products get their previous values back and new products are removed — unless they changed since or have orders."
          : "The products from this import are removed and the previous catalogue is put back.",
      [{ text: "Cancel", style: "cancel" }, { text: action === "retry" ? "Retry" : "Roll back", style: "destructive", onPress: () => run(action) }]);
  };

  const run = async (action: string) => {
    setBusy(true);
    try {
      const url = action === "rollback" ? `/admin/catalogue/jobs/${job.id}/rollback`
        : action === "retry" ? `/admin/catalogue/jobs/${job.id}/retry-failed` : `/admin/catalogue/jobs/${job.id}/decision`;
      const { data } = await api.post<any>(url, { action, password, reason: note });
      notify("Done", action === "rollback"
        ? `Restored ${data.restored} products${data.removed != null ? `, removed ${data.removed}, kept ${data.skipped} (changed since or ordered)` : ""}.`
        : action === "retry" ? `${data.rows} rows queued again.` : `Status: ${String(data.status).replace(/_/g, " ")}`);
      await openJob(job.id); load();
    } catch (e) { notify("Not allowed", formatApiError(e)); } finally { setBusy(false); }
  };

  return (
    <SafeAreaView style={s.safe} edges={["top"]}>
      <View style={s.header}>
        <TouchableOpacity onPress={() => (job ? setJob(null) : router.back())} style={s.iconBtn} testID="gw-back">
          <Feather name="arrow-left" size={20} color={colors.textMain} />
        </TouchableOpacity>
        <Text style={s.title}>{job ? "Verification report" : "JSON verification gateway"}</Text>
      </View>
      <ScrollView contentContainerStyle={{ padding: spacing.screen, paddingBottom: 60 }}
        refreshControl={<RefreshControl refreshing={refreshing} onRefresh={async () => { setRefreshing(true); await load(); setRefreshing(false); }} />}>
        {!job ? (
          <>
            <Text style={s.section}>VENDOR IMPORT HISTORY</Text>
            <ScrollView horizontal showsHorizontalScrollIndicator={false} style={{ marginBottom: 8 }}>
              {SEARCH_KEYS.map(([k, label]) => (
                <TouchableOpacity key={k} onPress={() => setSearchKey(k)} style={[s.chip, searchKey === k && s.chipOn]} testID={`gw-search-key-${k}`}>
                  <Text style={[s.chipText, searchKey === k && { color: "#fff" }]}>{label}</Text>
                </TouchableOpacity>
              ))}
              {["flagged", "rejected"].map((m) => (
                <TouchableOpacity key={m} onPress={() => setModeration(moderation === m ? "" : m)} style={[s.chip, moderation === m && s.chipOn]} testID={`gw-mod-${m}`}>
                  <Text style={[s.chipText, moderation === m && { color: "#fff" }]}>moderation {m}</Text>
                </TouchableOpacity>
              ))}
            </ScrollView>
            <View style={{ flexDirection: "row", gap: 8, marginBottom: 12 }}>
              <TextInput value={query} onChangeText={setQuery} onSubmitEditing={() => search()} returnKeyType="search" placeholder="Search…"
                placeholderTextColor={colors.textMuted} style={[s.input, { flex: 1, marginTop: 0 }]} testID="gw-search" />
              <TouchableOpacity onPress={() => search()} style={[s.btn, { paddingHorizontal: 16, marginTop: 0 }]} testID="gw-search-go"><Feather name="search" size={16} color="#fff" /></TouchableOpacity>
            </View>
            {found ? (
              <>
                <Text style={s.body}>{found.total} import(s) found · <Text onPress={() => { setFound(null); setQuery(""); setModeration(""); }} style={{ color: colors.primary, fontWeight: "800" }}>clear</Text></Text>
                {found.jobs.map((j) => (
                  <TouchableOpacity key={j.id} style={s.card} onPress={() => openJob(j.id)} testID={`gw-found-${j.id}`}>
                    <Text style={s.cardTitle}>{j.vendor_name || j.vendor_id} · {j.mode} · {j.status.replace(/_/g, " ")}</Text>
                    <Text style={s.body}>{j.filename} · {j.format?.supplier || "—"} · {j.format?.id || "—"}</Text>
                    <Text style={s.meta}>Import {j.id.slice(0, 8)} · {new Date(j.created_at).toLocaleString()} · new {j.progress?.new || 0} · updated {j.progress?.updated || 0} · rejected {j.progress?.rejected || 0} · review {j.progress?.pending_review || 0} · reports downloaded {j.downloads}</Text>
                  </TouchableOpacity>
                ))}
                {found.jobs.length < found.total ? (
                  <TouchableOpacity onPress={() => search(found.jobs.length)} style={s.btnGhost}><Text style={s.btnGhostText}>Load more</Text></TouchableOpacity>
                ) : null}
                <Text style={s.section}>APPROVAL QUEUE</Text>
              </>
            ) : null}
            <ScrollView horizontal showsHorizontalScrollIndicator={false} style={{ marginBottom: 12 }}>
              {FILTERS.map((f) => (
                <TouchableOpacity key={f} onPress={() => setFilter(f)} style={[s.chip, filter === f && s.chipOn]} testID={`gw-filter-${f}`}>
                  <Text style={[s.chipText, filter === f && { color: "#fff" }]}>{f.replace(/_/g, " ")} ({list.by_status[f] || 0})</Text>
                </TouchableOpacity>
              ))}
            </ScrollView>
            {list.jobs.length === 0 ? <Text style={s.body}>Nothing here.</Text> : list.jobs.map((j) => (
              <TouchableOpacity key={j.id} style={s.card} onPress={() => openJob(j.id)} testID={`gw-job-${j.id}`}>
                <Text style={s.cardTitle}>{j.vendor_name || j.vendor_id} · {j.mode}</Text>
                <Text style={s.body}>{j.filename} · {mb(j.size)} · score {j.structure_score ?? "—"}% · risk {j.risk?.level ?? "—"}</Text>
                <Text style={s.meta}>{new Date(j.created_at).toLocaleString()}</Text>
              </TouchableOpacity>
            ))}
          </>
        ) : (
          <View style={s.card} testID="gw-detail">
            <Text style={s.cardTitle}>{job.vendor_name || job.vendor_id} · {job.mode.toUpperCase()}</Text>
            <Text style={s.body}>Status: {job.status.replace(/_/g, " ")}</Text>
            <Text style={s.body}>File: {job.filename} · {mb(job.size)}</Text>
            <Text style={s.mono}>SHA-256 {job.sha256}</Text>
            <Text style={s.body}>Format: {job.format ? `${job.format.name} · schema ${job.format.schema_version} · adapter ${job.format.adapter_version}` : "not recognised"}</Text>
            <Text style={s.body}>Structure compatibility: {job.structure_score ?? "—"}%</Text>
            <Text style={s.body}>Security risk: {job.risk?.level} ({Object.entries(job.risk?.counts || {}).map(([k, v]) => `${k} ${v}`).join(", ")})</Text>
            {job.counts && !job.progress ? <Text style={s.body}>Records {job.counts.total} · new {job.counts.new} · update {job.counts.update} · unchanged {job.counts.unchanged} · rejected {job.counts.rejected}</Text> : null}
            <Text style={s.body}>Approvals: {job.approvals_valid}/{job.approvals_needed}</Text>
            {(job.findings || []).length || (job.record_errors || []).length ? <Text style={s.section}>FINDINGS</Text> : null}
            {(job.findings || []).slice(0, 30).map((f: any, i: number) => <Text key={i} style={s.finding}>• [{f.severity}] {f.message}{f.where ? ` (${f.where})` : ""}</Text>)}
            {(job.record_errors || []).slice(0, 10).map((e: any) => <Text key={e.index} style={s.finding}>• Record {e.index + 1}: {e.errors.join("; ")}</Text>)}
            {job.uploader_id ? <Text style={s.meta}>Uploaded by {job.uploader_id} · approved by {(job.approvals || []).map((a: any) => a.approver_id).join(", ") || "—"}</Text> : null}
            {job.rolled_back_at ? <Text style={s.body}>Rolled back {new Date(job.rolled_back_at).toLocaleString()}{job.rollback_result ? ` · restored ${job.rollback_result.restored}, removed ${job.rollback_result.removed}, kept ${job.rollback_result.skipped}` : ""}</Text> : null}
            {["completed", "rolled_back", "failed"].includes(job.status) && job.progress ? <ImportReport job={job} base="/admin/catalogue/jobs" /> : null}
            <Text style={s.section}>HISTORY</Text>
            {(job.history || []).slice(-12).map((h: any, i: number) => <Text key={i} style={s.meta}>{new Date(h.at).toLocaleString()} · {h.event} · {h.role || ""}</Text>)}
            <TextInput value={note} onChangeText={setNote} placeholder="Review note / reason" placeholderTextColor={colors.textMuted} style={s.input} testID="gw-note" />
            <TextInput value={password} onChangeText={setPassword} placeholder="Your admin password (to approve or undo)" secureTextEntry placeholderTextColor={colors.textMuted} style={s.input} testID="gw-password" />
            {busy ? <ActivityIndicator color={colors.primary} /> : (
              <View style={s.actions}>
                {["pending_admin_review", "pending_second_approval"].includes(job.status) ? (
                  <TouchableOpacity onPress={() => act("approve")} style={s.btn} testID="gw-approve"><Text style={s.btnText}>Approve</Text></TouchableOpacity>
                ) : null}
                {!CLOSED.has(job.status) ? (
                  <>
                    <TouchableOpacity onPress={() => act("request_correction")} style={s.btnGhost} testID="gw-correction"><Text style={s.btnGhostText}>Request correction</Text></TouchableOpacity>
                    <TouchableOpacity onPress={() => act("reject")} style={[s.btnGhost, { borderColor: "#B3261E" }]} testID="gw-reject"><Text style={[s.btnGhostText, { color: "#B3261E" }]}>Reject</Text></TouchableOpacity>
                  </>
                ) : null}
                {job.status === "completed" ? (
                  <TouchableOpacity onPress={() => act("rollback")} style={[s.btnGhost, { borderColor: "#B3261E" }]} testID="gw-rollback"><Text style={[s.btnGhostText, { color: "#B3261E" }]}>{job.mode === "replace" ? "Roll back to previous catalogue" : "Undo this merge"}</Text></TouchableOpacity>
                ) : null}
                {job.status === "completed" && job.mode === "merge" && job.progress?.error ? (
                  <TouchableOpacity onPress={() => act("retry")} style={s.btnGhost} testID="gw-retry"><Text style={s.btnGhostText}>Retry {job.progress.error} failed rows</Text></TouchableOpacity>
                ) : null}
              </View>
            )}
          </View>
        )}
      </ScrollView>
    </SafeAreaView>
  );
}

const s = StyleSheet.create({
  safe: { flex: 1, backgroundColor: colors.bg },
  header: { flexDirection: "row", alignItems: "center", gap: 8, paddingHorizontal: spacing.screen, paddingVertical: 10 },
  iconBtn: { width: 44, height: 44, alignItems: "center", justifyContent: "center" },
  title: { fontSize: 18, fontWeight: "800", color: colors.textMain },
  card: { backgroundColor: colors.surface, borderRadius: radii.card, padding: 16, marginBottom: 12, borderWidth: 1, borderColor: colors.border },
  cardTitle: { fontSize: 15, fontWeight: "800", color: colors.textMain, marginBottom: 4 },
  body: { fontSize: 13, color: colors.textMuted, lineHeight: 19, marginBottom: 4 },
  meta: { fontSize: 11.5, color: colors.textMuted, marginBottom: 2 },
  mono: { fontSize: 11, color: colors.textMain, marginBottom: 4 },
  finding: { fontSize: 12.5, color: colors.textMain, marginBottom: 3 },
  section: { fontSize: 12, fontWeight: "800", color: colors.textMuted, marginTop: 12, marginBottom: 6, letterSpacing: 0.5 },
  chip: { paddingHorizontal: 12, minHeight: 40, justifyContent: "center", borderRadius: 20, borderWidth: 1, borderColor: colors.border, marginRight: 8 },
  chipOn: { backgroundColor: colors.primary, borderColor: colors.primary },
  chipText: { fontSize: 12.5, fontWeight: "700", color: colors.textMain, textTransform: "capitalize" },
  input: { borderWidth: 1, borderColor: colors.border, borderRadius: radii.input, minHeight: 46, paddingHorizontal: 12, color: colors.textMain, marginTop: 10 },
  actions: { gap: 8, marginTop: 10 },
  btn: { minHeight: 48, borderRadius: radii.button, backgroundColor: colors.primary, alignItems: "center", justifyContent: "center" },
  btnText: { color: "#fff", fontWeight: "800" },
  btnGhost: { minHeight: 48, borderRadius: radii.button, borderWidth: 1, borderColor: colors.primary, alignItems: "center", justifyContent: "center" },
  btnGhostText: { color: colors.primary, fontWeight: "800" },
});
