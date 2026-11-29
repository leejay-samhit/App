/**
 * Admin → Campaigns & festivals (Nov 2026). Calendar of festivals, seasons and
 * important days stored on the server (add events any time, no app update).
 * Movable dates are entered per year and must be ticked "verified" before a
 * campaign can go live. Preview uses the same renderer customers see.
 */
import React, { useCallback, useEffect, useMemo, useState } from "react";
import { ActivityIndicator, ScrollView, StyleSheet, Switch, Text, TextInput, TouchableOpacity, View } from "react-native";
import { SafeAreaView } from "react-native-safe-area-context";
import { Feather } from "@expo/vector-icons";
import { useRouter } from "expo-router";
import { api, formatApiError } from "../../src/api";
import { colors, radii, spacing } from "../../src/theme";
import { popup } from "../../src/popup";
import { pickAndFitImage } from "../../src/image-fitter";
import { CampaignBackdrop, CampaignBanner } from "../../src/campaign";

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
const STATUS_TINT: Record<string, string> = { active: colors.success, scheduled: colors.primary, paused: colors.warning, ended: colors.textMuted, draft: colors.textMuted };
const list = (s: string) => s.split(",").map((x) => x.trim()).filter(Boolean);

export default function CampaignsAdmin() {
  const router = useRouter();
  const [rows, setRows] = useState<any[] | null>(null);
  const [screens, setScreens] = useState<string[]>([]);
  const [q, setQ] = useState("");
  const [open, setOpen] = useState<any>(null);
  const [err, setErr] = useState("");

  const load = useCallback(async () => {
    try { const { data } = await api.get("/admin/campaigns"); setRows(data.items); setScreens(data.screens); setErr(""); }
    catch (e) { setErr(formatApiError(e)); }
  }, []);
  useEffect(() => { load(); }, [load]);

  const shown = useMemo(() => (rows || []).filter((r) => !q || r.name.toLowerCase().includes(q.toLowerCase())), [rows, q]);

  const create = async () => {
    try { const { data } = await api.post("/admin/campaigns", { name: q.trim() || "New campaign" }); await load(); setOpen(data); }
    catch (e) { popup.error(formatApiError(e), "Could not create the campaign"); }
  };

  if (open) return <Editor c={open} screens={screens} onClose={() => { setOpen(null); load(); }} />;
  return (
    <SafeAreaView style={st.safe} edges={["top"]}>
      <View style={st.header}>
        <TouchableOpacity onPress={() => router.back()} style={st.icon} testID="camp-back"><Feather name="arrow-left" size={20} color={colors.textMain} /></TouchableOpacity>
        <Text style={st.title}>Campaigns & festivals</Text>
      </View>
      <View style={st.searchRow}>
        <TextInput value={q} onChangeText={setQ} placeholder="Search or name a new campaign" placeholderTextColor={colors.textMuted} style={st.input} testID="camp-search" />
        <TouchableOpacity onPress={create} style={st.btn} testID="camp-new"><Text style={st.btnText}>New</Text></TouchableOpacity>
      </View>
      {err ? <Text style={[st.muted, { color: colors.error, padding: spacing.screen }]}>{err}</Text> : !rows ? <ActivityIndicator color={colors.primary} style={{ marginTop: 40 }} /> : (
        <ScrollView contentContainerStyle={{ padding: spacing.screen, paddingBottom: 60 }}>
          {MONTHS.map((m, i) => {
            const items = shown.filter((r) => r.month === i + 1);
            if (!items.length) return null;
            return (
              <View key={m} style={{ marginBottom: 14 }}>
                <Text style={st.month}>{m}</Text>
                {items.map((r) => (
                  <TouchableOpacity key={r.id} onPress={() => setOpen(r)} style={st.row} testID={`camp-${r.id}`}>
                    <View style={{ flex: 1 }}>
                      <Text style={st.name}>{r.name}</Text>
                      <Text style={st.muted}>
                        {r.kind} · {r.window ? `${r.window.start}${r.window.end !== r.window.start ? ` → ${r.window.end}` : ""}${r.window.live ? " · today" : ""}` : "date not set for this year"}
                        {(r.regions?.states || []).length ? ` · ${r.regions.states.join(", ")}` : (r.regions?.pincodes || []).length ? ` · ${r.regions.pincodes.length} pincodes` : " · all India"}
                      </Text>
                    </View>
                    <Text style={[st.chip, { color: STATUS_TINT[r.status] || colors.textMuted }]}>{r.status}</Text>
                  </TouchableOpacity>
                ))}
              </View>
            );
          })}
        </ScrollView>
      )}
    </SafeAreaView>
  );
}

function Editor({ c: initial, screens, onClose }: { c: any; screens: string[]; onClose: () => void }) {
  const [c, setC] = useState<any>(initial);
  const [f, setF] = useState({
    name: initial.name, title: initial.banner?.title || "", subtitle: initial.banner?.subtitle || "",
    primary: initial.colors?.primary || "", accent: initial.colors?.accent || "", intensity: initial.intensity || 1,
    states: (initial.regions?.states || []).join(", "), pincodes: (initial.regions?.pincodes || []).join(", "),
    categories: (initial.products?.categories || []).join(", "), dates: initial.dates || [], priority: String(initial.priority ?? 40),
    endDate: initial.manual_end || "",
  });
  const [preview, setPreview] = useState<any>(null);
  const [busy, setBusy] = useState("");
  const set = (k: string, v: any) => setF((x) => ({ ...x, [k]: v }));

  const save = async () => {
    setBusy("save");
    try {
      const { data } = await api.put(`/admin/campaigns/${c.id}`, {
        name: f.name, intensity: f.intensity, priority: Number(f.priority) || 0,
        banner: { title: f.title, subtitle: f.subtitle }, colors: { primary: f.primary, accent: f.accent },
        regions: { states: list(f.states), pincodes: list(f.pincodes) },
        products: { mode: "categories", categories: list(f.categories) }, dates: f.dates,
      });
      setC(data); return true;
    } catch (e) { popup.error(formatApiError(e), "Not saved"); return false; } finally { setBusy(""); }
  };
  const doPreview = async () => {
    if (!(await save())) return;
    try { const { data } = await api.get(`/admin/campaigns/${c.id}/preview`); setPreview(data.campaign); }
    catch (e) { popup.error(formatApiError(e), "Preview failed"); }
  };
  const status = async (action: string) => {
    if (action.startsWith("activate") && !(await save())) return;
    setBusy(action);
    try {
      const { data } = await api.post(`/admin/campaigns/${c.id}/status`, { action, end_date: f.endDate || undefined });
      setC(data);
      popup.success(action === "end" ? "The campaign ended and the normal Slangcart look is back." : `Status: ${data.status}.`, "Campaign updated");
    } catch (e) { popup.error(formatApiError(e), "Could not change the campaign"); } finally { setBusy(""); }
  };
  const uploadBg = async (screen: string) => {
    const img = await pickAndFitImage("banner_slider");
    if (!img) return;
    setBusy(`bg-${screen}`);
    try { await api.post(`/admin/campaigns/${c.id}/background`, { screen, image: img, opacity: 0.18 }); const { data } = await api.get(`/admin/campaigns/${c.id}`); setC(data); }
    catch (e) { popup.error(formatApiError(e), "Background not saved"); } finally { setBusy(""); }
  };
  const field = (k: string, label: string, ph = "") => (
    <View style={{ marginTop: 10 }}>
      <Text style={st.label}>{label}</Text>
      <TextInput value={(f as any)[k]} onChangeText={(v) => set(k, v)} placeholder={ph} placeholderTextColor={colors.textMuted} style={st.input} testID={`camp-f-${k}`} />
    </View>
  );

  return (
    <SafeAreaView style={st.safe} edges={["top"]}>
      <View style={st.header}>
        <TouchableOpacity onPress={onClose} style={st.icon} testID="camp-editor-back"><Feather name="arrow-left" size={20} color={colors.textMain} /></TouchableOpacity>
        <Text style={st.title} numberOfLines={1}>{c.name}</Text>
        <Text style={[st.chip, { color: STATUS_TINT[c.status] }]} testID="camp-status">{c.status}</Text>
      </View>
      <ScrollView contentContainerStyle={{ padding: spacing.screen, paddingBottom: 80 }} keyboardShouldPersistTaps="handled">
        {field("name", "Name")}
        {field("title", "Banner title")}
        {field("subtitle", "Banner subtitle")}
        <Text style={[st.label, { marginTop: 12 }]}>Intensity</Text>
        <View style={st.rowWrap}>
          {[1, 2, 3].map((n) => (
            <TouchableOpacity key={n} onPress={() => set("intensity", n)} style={[st.pill, f.intensity === n && st.pillOn]} testID={`camp-int-${n}`}>
              <Text style={[st.pillText, f.intensity === n && { color: colors.primaryFg }]}>{["Subtle", "Festive", "Celebration"][n - 1]}</Text>
            </TouchableOpacity>
          ))}
        </View>
        {field("primary", "Primary colour (national campaigns only)", "#4C1D95")}
        {field("accent", "Accent colour", "#F59E0B")}
        {field("states", "States (empty = all India)", "Tamil Nadu, Kerala")}
        {field("pincodes", "Pincodes", "600001, 682001")}
        {field("categories", "Product categories to promote", "Sweets, Gifts")}
        {field("priority", "Priority (higher wins when campaigns overlap)")}
        <Text style={[st.label, { marginTop: 12 }]}>{c.fixed_date ? `Fixed date every year: ${c.fixed_date}` : "Dates (enter this year's dates and tick verified)"}</Text>
        {f.dates.map((d: any, i: number) => (
          <View key={i} style={st.dateRow}>
            <TextInput value={d.start} onChangeText={(v) => set("dates", f.dates.map((x: any, j: number) => (j === i ? { ...x, start: v } : x)))} placeholder="2026-11-08" placeholderTextColor={colors.textMuted} style={[st.input, st.dateInput]} testID={`camp-date-start-${i}`} />
            <TextInput value={d.end} onChangeText={(v) => set("dates", f.dates.map((x: any, j: number) => (j === i ? { ...x, end: v } : x)))} placeholder="2026-11-12" placeholderTextColor={colors.textMuted} style={[st.input, st.dateInput]} testID={`camp-date-end-${i}`} />
            <Switch value={!!d.verified} onValueChange={(v) => set("dates", f.dates.map((x: any, j: number) => (j === i ? { ...x, verified: v } : x)))} testID={`camp-date-ver-${i}`} />
          </View>
        ))}
        <TouchableOpacity onPress={() => set("dates", [...f.dates, { start: "", end: "", verified: false }])} style={st.ghost} testID="camp-add-date"><Text style={st.ghostText}>+ Add dates</Text></TouchableOpacity>

        <Text style={[st.label, { marginTop: 14 }]}>Backgrounds (soft, behind content — never on checkout, wallet or security screens)</Text>
        {screens.map((s) => (
          <View key={s} style={st.bgRow}>
            <Text style={[st.name, { flex: 1 }]}>{s}</Text>
            <Text style={st.muted}>{c.backgrounds?.[s] ? "set" : "none"}</Text>
            <TouchableOpacity disabled={!!busy} onPress={() => uploadBg(s)} style={st.ghost} testID={`camp-bg-${s}`}><Text style={st.ghostText}>{busy === `bg-${s}` ? "Uploading…" : "Upload"}</Text></TouchableOpacity>
          </View>
        ))}

        <View style={st.rowWrap}>
          <TouchableOpacity disabled={!!busy} onPress={save} style={st.ghost} testID="camp-save"><Text style={st.ghostText}>Save draft</Text></TouchableOpacity>
          <TouchableOpacity disabled={!!busy} onPress={doPreview} style={st.ghost} testID="camp-preview"><Text style={st.ghostText}>Preview</Text></TouchableOpacity>
        </View>
        {preview ? (
          <View style={st.preview} testID="camp-preview-box">
            <CampaignBackdrop screen="shop" campaign={preview} />
            <Text style={[st.muted, { marginBottom: 8 }]}>Customer Shop preview · {preview.products?.length || 0} eligible products (in stock, approved vendors)</Text>
            <CampaignBanner campaign={preview} />
          </View>
        ) : null}
        <View style={st.rowWrap}>
          <TouchableOpacity disabled={!!busy} onPress={() => status("activate")} style={st.btn} testID="camp-activate"><Text style={st.btnText}>Preview & activate (on its dates)</Text></TouchableOpacity>
        </View>
        {field("endDate", "…or Activate now until (YYYY-MM-DD)", "2026-12-31")}
        <View style={st.rowWrap}>
          <TouchableOpacity disabled={!!busy || !f.endDate} onPress={() => status("activate_now")} style={[st.btn, !f.endDate && { opacity: 0.5 }]} testID="camp-activate-now"><Text style={st.btnText}>Activate now</Text></TouchableOpacity>
          <TouchableOpacity disabled={!!busy} onPress={() => status("pause")} style={st.ghost} testID="camp-pause"><Text style={st.ghostText}>Pause</Text></TouchableOpacity>
          <TouchableOpacity disabled={!!busy} onPress={() => popup.confirm({ title: "End this campaign?", message: "Customers go back to the normal Slangcart look straight away.", confirmText: "End", destructive: true, onConfirm: () => status("end") })} style={st.ghost} testID="camp-end"><Text style={[st.ghostText, { color: colors.error }]}>End</Text></TouchableOpacity>
        </View>
      </ScrollView>
    </SafeAreaView>
  );
}

const st = StyleSheet.create({
  safe: { flex: 1, backgroundColor: colors.background },
  header: { flexDirection: "row", alignItems: "center", gap: 10, paddingHorizontal: spacing.screen, paddingVertical: 8 },
  icon: { width: 44, height: 44, borderRadius: 22, alignItems: "center", justifyContent: "center", backgroundColor: colors.surface, borderWidth: 1, borderColor: colors.border },
  title: { flex: 1, fontSize: 20, fontWeight: "800", color: colors.textMain },
  searchRow: { flexDirection: "row", gap: 8, paddingHorizontal: spacing.screen },
  input: { minHeight: 44, borderWidth: 1, borderColor: colors.border, borderRadius: radii.input, paddingHorizontal: 12, color: colors.textMain, backgroundColor: colors.surface, flexGrow: 1 },
  btn: { minHeight: 44, paddingHorizontal: 16, borderRadius: 999, backgroundColor: colors.primary, alignItems: "center", justifyContent: "center" },
  btnText: { color: colors.primaryFg, fontWeight: "800" },
  ghost: { minHeight: 44, paddingHorizontal: 14, borderRadius: 999, borderWidth: 1, borderColor: colors.border, alignItems: "center", justifyContent: "center" },
  ghostText: { color: colors.textMain, fontWeight: "700" },
  month: { fontSize: 13, fontWeight: "900", color: colors.textMuted, marginBottom: 6, textTransform: "uppercase" },
  row: { flexDirection: "row", alignItems: "center", gap: 10, padding: 12, borderRadius: 14, backgroundColor: colors.surface, borderWidth: 1, borderColor: colors.border, marginBottom: 8, minHeight: 56 },
  name: { fontSize: 14, fontWeight: "700", color: colors.textMain },
  muted: { fontSize: 12, color: colors.textMuted, marginTop: 2 },
  chip: { fontSize: 12, fontWeight: "800", textTransform: "uppercase" },
  label: { fontSize: 12, fontWeight: "700", color: colors.textMuted, marginBottom: 4 },
  rowWrap: { flexDirection: "row", flexWrap: "wrap", gap: 8, marginTop: 12 },
  pill: { minHeight: 40, paddingHorizontal: 14, borderRadius: 999, backgroundColor: colors.surfaceMuted, justifyContent: "center" },
  pillOn: { backgroundColor: colors.primary },
  pillText: { fontWeight: "700", color: colors.textMain },
  dateInput: { flex: 1, flexGrow: 1, flexShrink: 1, minWidth: 0 },
  dateRow: { flexDirection: "row", gap: 8, alignItems: "center", marginTop: 8 },
  bgRow: { flexDirection: "row", alignItems: "center", gap: 10, marginTop: 8 },
  preview: { marginTop: 12, padding: 12, borderRadius: radii.card, borderWidth: 1, borderColor: colors.border, overflow: "hidden", backgroundColor: colors.background, minHeight: 160 },
});
