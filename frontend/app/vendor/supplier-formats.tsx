/**
 * Vendor → Product Management → Supplier Format Setup / My Supplier Formats (Nov 2026).
 * Vendors create and test formats; only an admin can approve them.
 */
import React, { useCallback, useEffect, useState } from "react";
import { View, Text, TouchableOpacity, ScrollView, ActivityIndicator, RefreshControl, StyleSheet } from "react-native";
import { SafeAreaView } from "react-native-safe-area-context";
import { Feather } from "@expo/vector-icons";
import { useRouter } from "expo-router";

import { api, formatApiError } from "../../src/api";
import { colors, spacing } from "../../src/theme";
import { notify } from "../../src/notify";
import { SupplierFormatEditor, sfStyles as s } from "../../src/supplier-format-editor";
import { VersionCard, SF_STATUS } from "../../src/supplier-format-card";

const BASE = "/vendor/me/supplier-formats";
const OPEN = ["draft", "testing", "pending_approval", "changes_requested"];

export default function SupplierFormats() {
  const router = useRouter();
  const [list, setList] = useState<{ formats: any[]; shared: any[] } | null>(null);
  const [error, setError] = useState("");
  const [open, setOpen] = useState<any>(null);
  const [editing, setEditing] = useState<null | "new" | "version">(null);
  const [busy, setBusy] = useState(false);
  const [refreshing, setRefreshing] = useState(false);

  const load = useCallback(async () => {
    try { const { data } = await api.get<any>(BASE); setList(data); setError(""); }
    catch (e) { setError(formatApiError(e) || "Couldn't load your formats."); }
  }, []);
  useEffect(() => { load(); }, [load]);
  const reopen = async (id: string) => {
    try { const { data } = await api.get<any>(`${BASE}/${id}`); setOpen(data); } catch (e) { notify("Couldn't load", formatApiError(e)); }
  };

  const act = async (v: any, action: "test" | "submit" | "withdraw") => {
    setBusy(true);
    try {
      const { data } = await api.post<any>(`${BASE}/${open.id}/versions/${v.version}/${action}`);
      if (action === "test") {
        notify(data.report.passed ? "Test passed" : "Test failed", data.report.passed
          ? "You can now submit this version for admin approval."
          : `${data.report.invalid_rows} of ${data.report.tested_rows} rows failed${data.report.detected_as_self ? "" : " · the sample isn't recognised as this format"}${data.report.conflicts_with?.length ? " · clashes with another format" : ""}.`);
      } else notify("Done", action === "submit" ? "Sent to the admin for approval." : "Version withdrawn.");
      await reopen(open.id); load();
    } catch (e) { notify("Not possible", formatApiError(e)); } finally { setBusy(false); }
  };

  const back = () => (editing ? setEditing(null) : open ? setOpen(null) : router.canGoBack() ? router.back() : router.replace("/vendor" as any));
  const hasOpenVersion = open?.versions?.some((v: any) => OPEN.includes(v.status));
  return (
    <SafeAreaView style={st.safe} edges={["top"]}>
      <View style={st.header}>
        <TouchableOpacity onPress={back} style={st.iconBtn} testID="sf-back"><Feather name="arrow-left" size={20} color={colors.textMain} /></TouchableOpacity>
        <Text style={st.title}>{editing ? "Supplier format setup" : open ? `${open.supplier_name} · ${open.name}` : "My supplier formats"}</Text>
      </View>
      <ScrollView contentContainerStyle={{ padding: spacing.screen, paddingBottom: 60 }} keyboardShouldPersistTaps="handled"
        refreshControl={<RefreshControl refreshing={refreshing} onRefresh={async () => { setRefreshing(true); await load(); if (open) await reopen(open.id); setRefreshing(false); }} />}>
        {editing ? (
          <SupplierFormatEditor base={BASE} formatId={editing === "version" ? open?.id : undefined}
            onSaved={async (d) => { setEditing(null); await load(); await reopen(d.format?.id || d.id); notify("Saved", "Now run a test on the sample."); }}
            onCancel={() => setEditing(null)} />
        ) : open ? (
          <>
            <Text style={s.body}>Status: {SF_STATUS[open.status] || open.status}{open.state_reason ? ` · ${open.state_reason}` : ""}</Text>
            {!hasOpenVersion && open.state !== "disabled" ? (
              <TouchableOpacity onPress={() => setEditing("version")} style={s.btnGhost} testID="sf-new-version">
                <Feather name="git-branch" size={16} color={colors.primary} /><Text style={s.btnGhostText}>Create a new version</Text>
              </TouchableOpacity>
            ) : null}
            <Text style={s.section}>VERSIONS</Text>
            {open.versions.map((v: any) => (
              <VersionCard key={v.version} v={v} active={open.active_version === v.version}>
                {busy ? <ActivityIndicator color={colors.primary} /> : (
                  <>
                    {["draft", "testing", "changes_requested"].includes(v.status) ? (
                      <TouchableOpacity onPress={() => act(v, "test")} style={s.btn} testID={`sf-test-${v.version}`}><Text style={s.btnText}>Test on sample</Text></TouchableOpacity>
                    ) : null}
                    {v.status === "testing" && v.test_report?.passed ? (
                      <TouchableOpacity onPress={() => act(v, "submit")} style={s.btn} testID={`sf-submit-${v.version}`}><Text style={s.btnText}>Submit for admin approval</Text></TouchableOpacity>
                    ) : null}
                    {OPEN.includes(v.status) ? (
                      <TouchableOpacity onPress={() => notify("Withdraw this version?", "You can create a new one afterwards.", [
                        { text: "Keep", style: "cancel" }, { text: "Withdraw", style: "destructive", onPress: () => act(v, "withdraw") }])}
                        style={s.btnGhost} testID={`sf-withdraw-${v.version}`}><Text style={s.btnGhostText}>Withdraw</Text></TouchableOpacity>
                    ) : null}
                  </>
                )}
              </VersionCard>
            ))}
          </>
        ) : (
          <>
            <View style={s.card}>
              <Text style={s.title}>Supplier format setup</Text>
              <Text style={s.body}>Teach Slangcart how to read your supplier's product file once; after admin approval, files in that format import automatically from Catalogue import.</Text>
              <TouchableOpacity onPress={() => setEditing("new")} style={s.btn} testID="sf-new"><Feather name="plus" size={16} color="#fff" /><Text style={s.btnText}>New supplier format</Text></TouchableOpacity>
              <TouchableOpacity onPress={() => router.push("/vendor/json-import" as any)} style={s.btnGhost} testID="sf-go-import"><Text style={s.btnGhostText}>Import a file & download reports</Text></TouchableOpacity>
            </View>
            {error ? <Text style={[s.body, { color: "#B3261E" }]} testID="sf-error">{error}</Text> : null}
            {!list && !error ? <ActivityIndicator color={colors.primary} /> : null}
            {list?.formats.length === 0 ? <Text style={s.body}>No supplier formats yet.</Text> : null}
            {list?.formats.map((f) => (
              <TouchableOpacity key={f.id} style={s.card} onPress={() => setOpen(f)} testID={`sf-format-${f.id}`}>
                <Text style={s.title}>{f.supplier_name} · {f.name}</Text>
                <Text style={s.body}>{SF_STATUS[f.status] || f.status}{f.active_version ? ` · v${f.active_version} in use` : ""} · {f.versions.length} version(s)</Text>
              </TouchableOpacity>
            ))}
            {list?.shared?.length ? <Text style={s.section}>SHARED BY SLANGCART</Text> : null}
            {list?.shared?.map((f) => <Text key={f.id} style={s.body}>• {f.supplier_name} · {f.name} (v{f.active_version})</Text>)}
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
});
