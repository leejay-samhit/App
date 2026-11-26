/**
 * Vendor → Catalogue import (Nov 2026). Upload a JSON file once; the server
 * checks it, an admin approves it, you confirm, and it runs on the server —
 * you can close the app at any point after "Uploaded".
 */
import React, { useCallback, useEffect, useState } from "react";
import { View, Text, StyleSheet, TouchableOpacity, ScrollView, ActivityIndicator, RefreshControl } from "react-native";
import { SafeAreaView } from "react-native-safe-area-context";
import { Feather } from "@expo/vector-icons";
import { useRouter } from "expo-router";
import * as DocumentPicker from "expo-document-picker";

import { api, formatApiError } from "../../src/api";
import { colors, radii, spacing } from "../../src/theme";
import { notify } from "../../src/notify";
import { fileSize, sendPieces } from "../../src/chunk-upload";
import { ImportReport } from "../../src/import-report";

const LABEL: Record<string, string> = {
  uploading: "Uploading", scanning: "Checking file", validation_failed: "Needs fixing", quarantined: "Held for security review",
  rejected: "Rejected", pending_admin_review: "Waiting for admin", pending_second_approval: "Waiting for 2nd admin",
  correction_requested: "Admin asked for changes", pending_vendor_confirmation: "Ready — confirm to start",
  queued: "Starting", processing: "Importing", completed: "Done", failed: "Failed", rolled_back: "Rolled back", cancelled: "Cancelled",
};
const LIVE = new Set(["uploading", "scanning", "queued", "processing"]);

export default function JsonImport() {
  const router = useRouter();
  const [jobs, setJobs] = useState<any[]>([]);
  const [open, setOpen] = useState<any>(null);
  const [busy, setBusy] = useState("");
  const [refreshing, setRefreshing] = useState(false);
  const [loadError, setLoadError] = useState("");
  const [loaded, setLoaded] = useState(false);

  const load = useCallback(async () => {
    try { const { data } = await api.get<any>("/vendor/me/catalogue/jobs"); setJobs(data.jobs || []); setLoadError(""); }
    catch (e) { setLoadError(formatApiError(e) || "Couldn't load your imports — pull down to retry."); }
    finally { setLoaded(true); }
  }, []);
  const openJob = useCallback(async (id: string) => {
    try { const { data } = await api.get<any>(`/vendor/me/catalogue/jobs/${id}`); setOpen(data); } catch (e) { notify("Couldn't load", formatApiError(e)); }
  }, []);
  useEffect(() => { load(); }, [load]);
  // Real progress from the server's checkpoints, refreshed while anything runs.
  useEffect(() => {
    if (!jobs.some((j) => LIVE.has(j.status))) return;
    const t = setInterval(() => { load(); if (open && LIVE.has(open.status)) openJob(open.id); }, 4000);
    return () => clearInterval(t);
  }, [jobs, open, load, openJob]);

  const upload = useCallback(async (mode: "merge" | "replace") => {
    try {
      const res = await DocumentPicker.getDocumentAsync({ type: ["application/json", "text/csv", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", "*/*"], copyToCacheDirectory: true });
      if (res.canceled || !res.assets?.[0]) return;
      const a: any = res.assets[0];
      const f = { uri: a.uri, name: a.name || "catalogue.json", size: await fileSize(a), file: a.file };
      if (!f.size) throw new Error("The file is empty.");
      setBusy("Starting upload…");
      const { data } = await api.post<any>("/vendor/me/catalogue/jobs", { size: f.size, mode, filename: f.name });
      await sendPieces(f, data.piece_bytes, (seq, d) => api.post(`/vendor/me/catalogue/jobs/${data.job_id}/piece`, { seq, data: d }),
        (done, total) => setBusy(`Uploading ${done}/${total}…`));
      await api.post(`/vendor/me/catalogue/jobs/${data.job_id}/complete`);
      notify("Uploaded", "The server is checking your file. You can close the app — you'll get a notification.");
      await load(); openJob(data.job_id);
    } catch (e: any) {
      notify("Upload failed", formatApiError(e) || e?.message);
    } finally { setBusy(""); }
  }, [load, openJob]);

  const confirm = useCallback((job: any) => {
    notify(job.mode === "replace" ? "Replace your catalogue?" : "Start the merge?",
      job.mode === "replace"
        ? `All ${job.counts?.valid} approved products replace your current catalogue. Your old catalogue is kept so an admin can restore it.`
        : `${job.counts?.new} new, ${job.counts?.update} updated, ${job.counts?.unchanged} unchanged. Products not in the file stay.`,
      [{ text: "Cancel", style: "cancel" }, { text: "Confirm", style: job.mode === "replace" ? "destructive" : "default", onPress: async () => {
        try { await api.post(`/vendor/me/catalogue/jobs/${job.id}/confirm`, { sha256: job.sha256, mode: job.mode }); await load(); openJob(job.id); }
        catch (e) { notify("Couldn't start", formatApiError(e)); }
      } }]);
  }, [load, openJob]);

  const pr = open?.progress || {};
  return (
    <SafeAreaView style={s.safe} edges={["top"]}>
      <View style={s.header}>
        <TouchableOpacity onPress={() => (open ? setOpen(null) : router.canGoBack() ? router.back() : router.replace("/vendor" as any))} style={s.iconBtn} testID="jsonimp-back">
          <Feather name="arrow-left" size={20} color={colors.textMain} />
        </TouchableOpacity>
        <Text style={s.title}>{open ? "Import details" : "Catalogue import"}</Text>
      </View>
      <ScrollView contentContainerStyle={{ padding: spacing.screen, paddingBottom: 60 }}
        refreshControl={<RefreshControl refreshing={refreshing} onRefresh={async () => { setRefreshing(true); await load(); setRefreshing(false); }} />}>
        {!open ? (
          <>
            <View style={s.card}>
              <Text style={s.cardTitle}>Upload a catalogue file</Text>
              <Text style={s.body}>Slangcart backup files (JSON v1, v2) and your approved supplier formats (JSON, CSV or Excel). Every file is checked, approved by an admin and confirmed by you before anything changes.</Text>
              <TouchableOpacity onPress={() => router.push("/vendor/supplier-formats" as any)} style={s.linkRow} testID="jsonimp-formats">
                <Feather name="sliders" size={16} color={colors.primary} />
                <Text style={s.linkText}>Supplier formats — set up a new supplier file</Text>
                <Feather name="chevron-right" size={16} color={colors.textMuted} />
              </TouchableOpacity>
              <TouchableOpacity disabled={!!busy} onPress={() => upload("merge")} style={[s.btn, !!busy && s.dim]} testID="jsonimp-merge">
                <Feather name="plus-circle" size={16} color="#fff" /><Text style={s.btnText}>Merge — add & update</Text>
              </TouchableOpacity>
              <TouchableOpacity disabled={!!busy} onPress={() => upload("replace")} style={[s.btnGhost, !!busy && s.dim]} testID="jsonimp-replace">
                <Feather name="refresh-cw" size={16} color={colors.primary} /><Text style={s.btnGhostText}>Replace whole catalogue (2 admins)</Text>
              </TouchableOpacity>
              {busy ? <View style={s.row}><ActivityIndicator color={colors.primary} /><Text style={s.body}>{busy}</Text></View> : null}
            </View>
            <Text style={s.section}>MY IMPORTS</Text>
            {loadError ? <Text style={s.warn} testID="jsonimp-load-error">{loadError}</Text> : null}
            {!loaded ? <ActivityIndicator color={colors.primary} /> : null}
            {jobs.length === 0 && !loadError && loaded ? <Text style={s.body}>No imports yet.</Text> : jobs.map((j) => (
              <TouchableOpacity key={j.id} style={s.card} onPress={() => openJob(j.id)} testID={`jsonimp-job-${j.id}`}>
                <Text style={s.cardTitle}>{j.filename} · {j.mode}</Text>
                <Text style={s.body}>{LABEL[j.status] || j.status}{j.progress?.processed ? ` · ${j.progress.processed}/${j.counts?.total ?? "?"}` : ""}</Text>
                <Text style={s.meta}>{new Date(j.created_at).toLocaleString()}</Text>
              </TouchableOpacity>
            ))}
          </>
        ) : (
          <View style={s.card} testID="jsonimp-detail">
            <Text style={s.cardTitle}>{open.filename} · {open.mode}</Text>
            <Text style={s.status}>{LABEL[open.status] || open.status}</Text>
            {open.format ? <Text style={s.body}>Format: {open.format.name} (adapter {open.format.adapter_version})</Text> : null}
            {open.structure_score != null ? <Text style={s.body}>Structure score: {open.structure_score}% · Security risk: {open.risk?.level}</Text> : null}
            {open.counts && !open.progress ? <Text style={s.body}>Records {open.counts.total} · new {open.counts.new} · update {open.counts.update} · unchanged {open.counts.unchanged} · rejected {open.counts.rejected}</Text> : null}
            {LIVE.has(open.status) ? (
              <Text style={s.body}>Processed {pr.processed || 0} of {open.counts?.total ?? "?"} · new {pr.new || pr.created || 0} · updated {pr.updated || 0} · unchanged {pr.unchanged || 0} · rejected {pr.rejected || pr.failed || 0}</Text>
            ) : null}
            {["completed", "rolled_back", "failed"].includes(open.status) && open.progress ? (
              <ImportReport job={open} base="/vendor/me/catalogue/jobs" />
            ) : null}
            {open.decision_reason ? <Text style={s.warn}>Admin note: {open.decision_reason}</Text> : null}
            {open.error ? <Text style={s.warn}>Error: {open.error}</Text> : null}
            {(open.findings || []).slice(0, 8).map((f: any, i: number) => (
              <Text key={i} style={s.finding}>• [{f.severity}] {f.message}</Text>
            ))}
            {(open.record_errors || []).slice(0, 5).map((e: any) => (
              <Text key={e.index} style={s.finding}>• Record {e.index + 1} {e.name}: {e.errors.join("; ")}</Text>
            ))}
            {open.status === "pending_vendor_confirmation" ? (
              <TouchableOpacity onPress={() => confirm(open)} style={s.btn} testID="jsonimp-confirm">
                <Feather name="play" size={16} color="#fff" /><Text style={s.btnText}>Confirm & start</Text>
              </TouchableOpacity>
            ) : null}
            {["pending_admin_review", "pending_second_approval", "pending_vendor_confirmation", "correction_requested", "validation_failed"].includes(open.status) ? (
              <TouchableOpacity onPress={() => notify("Cancel this import?", "The uploaded file won't be imported.", [
                { text: "Keep it", style: "cancel" },
                { text: "Cancel import", style: "destructive", onPress: async () => {
                  try { await api.post(`/vendor/me/catalogue/jobs/${open.id}/cancel`); setOpen(null); load(); } catch (e) { notify("Couldn't cancel", formatApiError(e)); }
                } }])}
                style={s.btnGhost} testID="jsonimp-cancel">
                <Text style={s.btnGhostText}>Cancel this import</Text>
              </TouchableOpacity>
            ) : null}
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
  body: { fontSize: 13, color: colors.textMuted, lineHeight: 19, marginBottom: 6 },
  meta: { fontSize: 11.5, color: colors.textMuted },
  status: { fontSize: 14, fontWeight: "800", color: colors.primary, marginBottom: 6 },
  warn: { fontSize: 13, color: "#B3261E", marginBottom: 6 },
  finding: { fontSize: 12.5, color: colors.textMain, marginBottom: 3 },
  section: { fontSize: 12, fontWeight: "800", color: colors.textMuted, marginVertical: 8, letterSpacing: 0.5 },
  row: { flexDirection: "row", alignItems: "center", gap: 8, marginTop: 10 },
  btn: { flexDirection: "row", gap: 8, alignItems: "center", justifyContent: "center", minHeight: 48, borderRadius: radii.button, backgroundColor: colors.primary, marginTop: 10 },
  btnText: { color: "#fff", fontWeight: "800" },
  btnGhost: { flexDirection: "row", gap: 8, alignItems: "center", justifyContent: "center", minHeight: 48, borderRadius: radii.button, borderWidth: 1, borderColor: colors.primary, marginTop: 10 },
  btnGhostText: { color: colors.primary, fontWeight: "800" },
  dim: { opacity: 0.5 },
  linkRow: { flexDirection: "row", alignItems: "center", gap: 8, minHeight: 44, marginTop: 6 },
  linkText: { flex: 1, color: colors.primary, fontWeight: "700", fontSize: 13 },
});
