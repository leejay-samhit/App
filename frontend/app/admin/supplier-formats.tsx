/**
 * Admin → Product Management → Supplier Format Management / Approvals /
 * Version history / Moderation rules (Nov 2026).
 */
import React, { useCallback, useEffect, useState } from "react";
import { View, Text, TouchableOpacity, ScrollView, ActivityIndicator, RefreshControl, StyleSheet, TextInput } from "react-native";
import { SafeAreaView } from "react-native-safe-area-context";
import { Feather } from "@expo/vector-icons";
import { useRouter } from "expo-router";

import { api, formatApiError } from "../../src/api";
import { colors, spacing } from "../../src/theme";
import { notify } from "../../src/notify";
import { SupplierFormatEditor, sfStyles as s } from "../../src/supplier-format-editor";
import { VersionCard, SF_STATUS } from "../../src/supplier-format-card";

const BASE = "/admin/supplier-formats";
const TABS: [string, string][] = [["pending_approval", "Approvals"], ["", "All formats"], ["rules", "Moderation rules"]];

export default function AdminSupplierFormats() {
  const router = useRouter();
  const [tab, setTab] = useState("pending_approval");
  const [q, setQ] = useState("");
  const [list, setList] = useState<{ formats: any[]; pending_approval: number } | null>(null);
  const [rules, setRules] = useState<any[]>([]);
  const [open, setOpen] = useState<any>(null);
  const [editing, setEditing] = useState<null | "new" | "version">(null);
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [refreshing, setRefreshing] = useState(false);
  const [rule, setRule] = useState({ value: "", action: "flag", kind: "keyword", reason: "" });

  const load = useCallback(async () => {
    try {
      if (tab === "rules") { const { data } = await api.get<any>("/admin/moderation/rules"); setRules(data.rules); return; }
      const { data } = await api.get<any>(BASE, { params: { ...(tab ? { status: tab } : {}), ...(q.trim() ? { q: q.trim() } : {}) } });
      setList(data);
    } catch (e) { notify("Couldn't load", formatApiError(e)); }
  }, [tab, q]);
  useEffect(() => { load(); }, [load]);
  const reopen = async (id: string) => {
    try { const { data } = await api.get<any>(`${BASE}/${id}`); setOpen(data); setReason(""); } catch (e) { notify("Couldn't load", formatApiError(e)); }
  };

  const decide = async (action: string, version?: number) => {
    setBusy(true);
    try {
      await api.post(`${BASE}/${open.id}/decision`, { action, version, reason });
      notify("Done", `${action.replace(/_/g, " ")} saved.`);
      await reopen(open.id); load();
    } catch (e) { notify("Not allowed", formatApiError(e)); } finally { setBusy(false); }
  };
  const confirmDecide = (action: string, title: string, version?: number) =>
    notify(title, reason ? `Reason: ${reason}` : "Add a reason in the box first if one is needed.", [
      { text: "Cancel", style: "cancel" }, { text: "Confirm", style: "destructive", onPress: () => decide(action, version) }]);
  const test = async (v: any) => {
    setBusy(true);
    try { const { data } = await api.post<any>(`${BASE}/${open.id}/versions/${v.version}/test`); notify(data.report.passed ? "Test passed" : "Test failed", `${data.report.valid_rows}/${data.report.tested_rows} rows valid.`); await reopen(open.id); }
    catch (e) { notify("Couldn't test", formatApiError(e)); } finally { setBusy(false); }
  };
  const addRule = async () => {
    try { await api.post("/admin/moderation/rules", rule); setRule({ ...rule, value: "", reason: "" }); load(); }
    catch (e) { notify("Couldn't add", formatApiError(e)); }
  };
  const offRule = (r: any) => notify("Turn off this rule?", r.value, [{ text: "Cancel", style: "cancel" }, { text: "Turn off", style: "destructive", onPress: async () => {
    try { await api.post(`/admin/moderation/rules/${r.id}/deactivate`); load(); } catch (e) { notify("Couldn't change", formatApiError(e)); }
  } }]);

  const back = () => (editing ? setEditing(null) : open ? setOpen(null) : router.back());
  return (
    <SafeAreaView style={st.safe} edges={["top"]}>
      <View style={st.header}>
        <TouchableOpacity onPress={back} style={st.iconBtn} testID="asf-back"><Feather name="arrow-left" size={20} color={colors.textMain} /></TouchableOpacity>
        <Text style={st.title} numberOfLines={1}>{editing ? "Supplier format setup" : open ? `${open.supplier_name} · ${open.name}` : "Supplier formats"}</Text>
      </View>
      <ScrollView contentContainerStyle={{ padding: spacing.screen, paddingBottom: 60 }} keyboardShouldPersistTaps="handled"
        refreshControl={<RefreshControl refreshing={refreshing} onRefresh={async () => { setRefreshing(true); await load(); if (open) await reopen(open.id); setRefreshing(false); }} />}>
        {editing ? (
          <SupplierFormatEditor base={BASE} admin formatId={editing === "version" ? open?.id : undefined}
            onSaved={async (d) => { setEditing(null); await load(); await reopen(d.format?.id || d.id); }} onCancel={() => setEditing(null)} />
        ) : open ? (
          <>
            <View style={s.card} testID="asf-detail">
              <Text style={s.body}>Vendor: {open.vendor ? `${open.vendor.shop_name || open.vendor.name} · ${open.vendor.email || ""} · ${open.vendor.id}` : "All vendors (Slangcart format)"}</Text>
              <Text style={s.body}>Format ID {open.id} · status {SF_STATUS[open.status] || open.status}{open.active_version ? ` · v${open.active_version} in use` : ""}</Text>
              {Object.entries<any>(open.samples || {}).slice(0, 1).map(([ver, smp]) => (
                <Text key={ver} style={s.body}>Sample v{ver}: {smp.filename} · {String(smp.file_type).toUpperCase()} · {smp.total_rows} rows · fields: {(smp.fields || []).map((f: any) => f.path).slice(0, 25).join(", ")}</Text>
              ))}
              <TextInput value={reason} onChangeText={setReason} placeholder="Reason / instructions for the vendor" placeholderTextColor={colors.textMuted} style={s.input} testID="asf-reason" />
              <View style={{ flexDirection: "row", flexWrap: "wrap", gap: 8 }}>
                {open.state === "active" && open.active_version ? <TouchableOpacity onPress={() => confirmDecide("suspend", "Suspend this format?")} style={[s.btnGhost, { flex: 1 }]} testID="asf-suspend"><Text style={s.btnGhostText}>Suspend</Text></TouchableOpacity> : null}
                {open.state === "suspended" ? <TouchableOpacity onPress={() => decide("reactivate")} style={[s.btnGhost, { flex: 1 }]} testID="asf-reactivate"><Text style={s.btnGhostText}>Reactivate</Text></TouchableOpacity> : null}
                {open.state !== "disabled" && open.active_version ? <TouchableOpacity onPress={() => confirmDecide("disable", "Disable this format for good?")} style={[s.btnGhost, { flex: 1, borderColor: "#B3261E" }]} testID="asf-disable"><Text style={[s.btnGhostText, { color: "#B3261E" }]}>Disable</Text></TouchableOpacity> : null}
              </View>
              {open.created_by_admin && !open.versions.some((v: any) => ["draft", "testing", "pending_approval", "changes_requested"].includes(v.status)) ? (
                <TouchableOpacity onPress={() => setEditing("version")} style={s.btnGhost} testID="asf-new-version"><Text style={s.btnGhostText}>Create a new version</Text></TouchableOpacity>
              ) : null}
            </View>
            {busy ? <ActivityIndicator color={colors.primary} /> : null}
            {open.versions.map((v: any) => (
              <VersionCard key={v.version} v={v} active={open.active_version === v.version}>
                {v.status === "pending_approval" ? (
                  <>
                    <TouchableOpacity onPress={() => decide("approve", v.version)} style={s.btn} testID={`asf-approve-${v.version}`}><Text style={s.btnText}>Approve & activate v{v.version}</Text></TouchableOpacity>
                    <TouchableOpacity onPress={() => decide("request_changes", v.version)} style={s.btnGhost} testID={`asf-changes-${v.version}`}><Text style={s.btnGhostText}>Request changes</Text></TouchableOpacity>
                    <TouchableOpacity onPress={() => confirmDecide("reject", "Reject this version?", v.version)} style={[s.btnGhost, { borderColor: "#B3261E" }]} testID={`asf-reject-${v.version}`}><Text style={[s.btnGhostText, { color: "#B3261E" }]}>Reject</Text></TouchableOpacity>
                  </>
                ) : null}
                {open.created_by_admin && ["draft", "testing"].includes(v.status) ? (
                  <>
                    <TouchableOpacity onPress={() => test(v)} style={s.btnGhost} testID={`asf-test-${v.version}`}><Text style={s.btnGhostText}>Test on sample</Text></TouchableOpacity>
                    {v.test_report?.passed ? <TouchableOpacity onPress={() => decide("activate", v.version)} style={s.btn} testID={`asf-activate-${v.version}`}><Text style={s.btnText}>Activate v{v.version}</Text></TouchableOpacity> : null}
                  </>
                ) : null}
              </VersionCard>
            ))}
          </>
        ) : (
          <>
            <ScrollView horizontal showsHorizontalScrollIndicator={false} style={{ marginBottom: 10 }}>
              {TABS.map(([k, label]) => (
                <TouchableOpacity key={k || "all"} onPress={() => setTab(k)} style={[st.chip, tab === k && st.chipOn]} testID={`asf-tab-${k || "all"}`}>
                  <Text style={[st.chipText, tab === k && { color: "#fff" }]}>{label}{k === "pending_approval" && list ? ` (${list.pending_approval})` : ""}</Text>
                </TouchableOpacity>
              ))}
            </ScrollView>
            {tab === "rules" ? (
              <>
                <View style={s.card}>
                  <Text style={s.title}>Add a rule</Text>
                  <Text style={s.body}>Keywords are matched as whole words in product names, descriptions, brands and categories. A photo rule blocks one exact photo (paste its /api/img/… link). Used for single products and every import.</Text>
                  <View style={{ flexDirection: "row", flexWrap: "wrap", gap: 8 }}>
                    {["keyword", "image_sha1"].map((k) => <TouchableOpacity key={k} onPress={() => setRule({ ...rule, kind: k })} style={[st.chip, rule.kind === k && st.chipOn]} testID={`asf-rule-kind-${k}`}><Text style={[st.chipText, rule.kind === k && { color: "#fff" }]}>{k === "keyword" ? "Keyword" : "Photo"}</Text></TouchableOpacity>)}
                    {["flag", "reject"].map((k) => <TouchableOpacity key={k} onPress={() => setRule({ ...rule, action: k })} style={[st.chip, rule.action === k && st.chipOn]} testID={`asf-rule-action-${k}`}><Text style={[st.chipText, rule.action === k && { color: "#fff" }]}>{k === "flag" ? "Send for review" : "Reject"}</Text></TouchableOpacity>)}
                  </View>
                  <TextInput value={rule.value} onChangeText={(v) => setRule({ ...rule, value: v })} placeholder={rule.kind === "keyword" ? "Word or phrase" : "Photo link"} placeholderTextColor={colors.textMuted} style={s.input} testID="asf-rule-value" />
                  <TextInput value={rule.reason} onChangeText={(v) => setRule({ ...rule, reason: v })} placeholder="Reason shown in reports" placeholderTextColor={colors.textMuted} style={s.input} testID="asf-rule-reason" />
                  <TouchableOpacity onPress={addRule} style={s.btn} testID="asf-rule-add"><Text style={s.btnText}>Add rule</Text></TouchableOpacity>
                </View>
                {rules.map((r) => (
                  <View key={r.id} style={[s.card, !r.active && { opacity: 0.5 }]}>
                    <Text style={s.title}>{r.kind === "keyword" ? `“${r.value}”` : `Photo ${r.value.slice(0, 10)}…`} · {r.action === "reject" ? "Reject" : "Review"}</Text>
                    <Text style={s.body}>{r.reason}{r.active ? "" : " · off"}</Text>
                    {r.active ? <TouchableOpacity onPress={() => offRule(r)} style={s.btnGhost} testID={`asf-rule-off-${r.id}`}><Text style={s.btnGhostText}>Turn off</Text></TouchableOpacity> : null}
                  </View>
                ))}
              </>
            ) : (
              <>
                <View style={{ flexDirection: "row", gap: 8 }}>
                  <TextInput value={q} onChangeText={setQ} placeholder="Search supplier, format, vendor…" placeholderTextColor={colors.textMuted} style={[s.input, { flex: 1, marginTop: 0 }]} testID="asf-search" />
                  <TouchableOpacity onPress={() => setEditing("new")} style={[s.btn, { marginTop: 0, paddingHorizontal: 14 }]} testID="asf-new"><Feather name="plus" size={16} color="#fff" /></TouchableOpacity>
                </View>
                {!list ? <ActivityIndicator color={colors.primary} style={{ marginTop: 12 }} /> : list.formats.length === 0 ? <Text style={[s.body, { marginTop: 12 }]}>Nothing here.</Text> : null}
                {list?.formats.map((f) => (
                  <TouchableOpacity key={f.id} style={[s.card, { marginTop: 10 }]} onPress={() => reopen(f.id)} testID={`asf-format-${f.id}`}>
                    <Text style={s.title}>{f.supplier_name} · {f.name}</Text>
                    <Text style={s.body}>{f.vendor_name || (f.vendor_id ? f.vendor_id : "All vendors")} · {SF_STATUS[f.status] || f.status} · {f.versions.length} version(s)</Text>
                  </TouchableOpacity>
                ))}
              </>
            )}
          </>
        )}
      </ScrollView>
    </SafeAreaView>
  );
}

const st = StyleSheet.create({
  safe: { flex: 1, backgroundColor: colors.bg },
  header: { flexDirection: "row", alignItems: "center", gap: 8, paddingHorizontal: spacing.screen, paddingVertical: 10 },
  iconBtn: { width: 44, height: 44, alignItems: "center", justifyContent: "center" },
  title: { flex: 1, fontSize: 18, fontWeight: "800", color: colors.textMain },
  chip: { paddingHorizontal: 14, minHeight: 44, marginBottom: 6, justifyContent: "center", borderRadius: 20, borderWidth: 1, borderColor: colors.border, marginRight: 8, backgroundColor: colors.surface },
  chipOn: { backgroundColor: colors.primary, borderColor: colors.primary },
  chipText: { fontSize: 13, fontWeight: "700", color: colors.textMain },
});
