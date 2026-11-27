/**
 * Admin → Photo recovery (Nov 2026). Finds product photos whose stored file is
 * missing and re-downloads them from their original source link. Super admin
 * only; the repair needs the admin password and can be rolled back.
 */
import React, { useCallback, useEffect, useRef, useState } from "react";
import { View, Text, TouchableOpacity, ScrollView, ActivityIndicator, StyleSheet, TextInput } from "react-native";
import { SafeAreaView } from "react-native-safe-area-context";
import { Feather } from "@expo/vector-icons";
import { useRouter } from "expo-router";

import { api, formatApiError } from "../../src/api";
import { colors, spacing } from "../../src/theme";
import { notify } from "../../src/notify";
import { sfStyles as s } from "../../src/supplier-format-editor";
import * as DocumentPicker from "expo-document-picker";
import { fileSize, sendPieces } from "../../src/chunk-upload";

export default function PhotoRecovery() {
  const router = useRouter();
  const [scan, setScan] = useState<any>(null);
  const [run, setRun] = useState<any>(null);
  const [password, setPassword] = useState("");
  const [domain, setDomain] = useState("");
  const [links, setLinks] = useState<any>(null);
  const [upload, setUpload] = useState("");

  const pickLinks = async () => {
    try {
      const res = await DocumentPicker.getDocumentAsync({ type: ["text/csv", "application/json", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", "*/*"], copyToCacheDirectory: true });
      if (res.canceled || !res.assets?.[0]) return;
      const a: any = res.assets[0];
      const f = { uri: a.uri, name: a.name || "links", size: await fileSize(a), file: a.file };
      const { data } = await api.post<any>("/admin/photos/recovery/link-file/start", { size: f.size, filename: f.name });
      await sendPieces(f, data.piece_bytes, (seq, d) => api.post(`/admin/photos/recovery/link-file/${data.upload_id}/piece`, { seq, data: d }),
        (done, total) => setUpload(`Uploading ${Math.round((done / total) * 100)}%`));
      setUpload("Reading the file…");
      const { data: r } = await api.post<any>(`/admin/photos/recovery/link-file/${data.upload_id}/complete`);
      setLinks(r);
    } catch (e: any) { notify("File not accepted", formatApiError(e) || e?.message); } finally { setUpload(""); }
  };
  const [busy, setBusy] = useState(false);
  const timer = useRef<any>(null);

  const poll = useCallback((id: string, set: (r: any) => void) => {
    clearInterval(timer.current);
    timer.current = setInterval(async () => {
      try {
        const { data } = await api.get<any>(`/admin/photos/recovery/runs/${id}`);
        set(data);
        if (!["scanning", "running"].includes(data.status)) clearInterval(timer.current);
      } catch { /* keep polling */ }
    }, 2000);
  }, []);
  useEffect(() => () => clearInterval(timer.current), []);
  useEffect(() => {                                        // last repair stays reachable (status + rollback)
    api.get<any>("/admin/photos/recovery/runs").then(({ data }) => {
      const last = (data.runs || []).find((r: any) => r.kind === "repair");
      if (last) { setRun(last); if (["running"].includes(last.status)) poll(last.id, (r) => setRun({ ...r, id: last.id })); }
    }).catch(() => {});
  }, [poll]);
  const plural = (n: number, one: string, many: string) => `${n} ${n === 1 ? one : many}`;

  const startScan = async () => {
    setBusy(true);
    try { const { data } = await api.post<any>("/admin/photos/recovery/scan", { shopify_domain: domain.trim() || undefined }); setScan({ status: "scanning" }); poll(data.run_id, setScan); }
    catch (e) { notify("Couldn't scan", formatApiError(e)); } finally { setBusy(false); }
  };
  const startRun = () => notify("Repair missing photos?", "Photos are downloaded again from their original links. Products only change where a photo comes back with a new fingerprint, and that can be rolled back.", [
    { text: "Cancel", style: "cancel" },
    { text: "Repair", onPress: async () => {
      setBusy(true);
      try { const { data } = await api.post<any>("/admin/photos/recovery/run", { password, shopify_domain: domain.trim() || undefined }); setRun({ id: data.run_id, status: "running" }); poll(data.run_id, (r) => setRun({ ...r, id: data.run_id })); }
      catch (e) { notify("Couldn't start", formatApiError(e)); } finally { setBusy(false); }
    } }]);
  const rollback = () => notify("Roll back changed photo links?", "Only products this repair changed, and only if nobody edited them since.", [
    { text: "Cancel", style: "cancel" },
    { text: "Roll back", style: "destructive", onPress: async () => {
      try { const { data } = await api.post<any>(`/admin/photos/recovery/runs/${run.id}/rollback`, { password }); setRun({ ...run, rolled_back: true }); notify("Rolled back", `${data.restored} restored, ${data.skipped_changed_since} changed since (kept).`); }
      catch (e) { notify("Couldn't roll back", formatApiError(e)); }
    } }]);

  const c = scan?.counts;
  const rc = run?.counts;
  return (
    <SafeAreaView style={st.safe} edges={["top"]}>
      <View style={st.header}>
        <TouchableOpacity onPress={() => router.back()} style={st.iconBtn} testID="pr-back"><Feather name="arrow-left" size={20} color={colors.textMain} /></TouchableOpacity>
        <Text style={st.title}>Photo recovery</Text>
      </View>
      <ScrollView contentContainerStyle={{ padding: spacing.screen, paddingBottom: 60 }} keyboardShouldPersistTaps="handled">
        <View style={s.card}>
          <Text style={s.title}>1 · Find missing photos</Text>
          <Text style={s.body}>Checks every product photo against photo storage. Read-only. If the catalogue came from a Shopify store, upload the store&apos;s product export or enter its address so photos can be fetched again by product handle.</Text>
          <TextInput value={domain} onChangeText={setDomain} autoCapitalize="none" autoCorrect={false} placeholder="Shopify store address (e.g. mystore.myshopify.com)" placeholderTextColor={colors.textMuted} style={s.input} testID="pr-domain" />
          <TouchableOpacity disabled={!!upload} onPress={pickLinks} style={[s.btnGhost, !!upload && s.dim]} testID="pr-link-file">
            {upload ? <ActivityIndicator color={colors.primary} /> : <Text style={s.btnGhostText} numberOfLines={1}>Upload store product export</Text>}
          </TouchableOpacity>
          {upload ? <Text style={s.body}>{upload}</Text> : null}
          {links ? <Text style={s.body} testID="pr-link-result">{plural(links.handles, "product", "products")} with {links.photo_links} photo links loaded · {links.matched_products} match your catalogue</Text> : null}
          <TouchableOpacity disabled={busy || scan?.status === "scanning"} onPress={startScan} style={[s.btn, (busy || scan?.status === "scanning") && s.dim]} testID="pr-scan">
            {scan?.status === "scanning" ? <ActivityIndicator color="#fff" /> : <Text style={s.btnText}>Scan photos</Text>}
          </TouchableOpacity>
          {c ? (
            <Text style={[s.body, { marginTop: 8 }]} testID="pr-scan-result">
              {plural(c.products_affected, "product has", "products have")} missing photos · {c.missing_photos} photos missing · {c.recoverable} have a saved original link · {c.no_source} have none{c.shopify_products ? ` · ${c.shopify_products} products have a Shopify handle${c.in_link_file ? ` · ${c.in_link_file} found in the uploaded export` : domain ? ` (store check: ${c.shopify_probe_ok || 0}/3 found)` : " — upload the store's product export to use it"}` : ""}
            </Text>
          ) : null}
        </View>
        {(c && (c.recoverable > 0 || c.in_link_file > 0 || (c.shopify_products > 0 && domain.trim()))) || run ? (
          <View style={s.card}>
            <Text style={s.title}>2 · Repair</Text>
            <TextInput value={password} onChangeText={setPassword} secureTextEntry placeholder="Your admin password" placeholderTextColor={colors.textMuted} style={s.input} testID="pr-password" />
            <TouchableOpacity disabled={busy || !password || run?.status === "running"} onPress={startRun} style={[s.btn, (busy || !password || run?.status === "running") && s.dim]} testID="pr-run">
              {run?.status === "running" ? <ActivityIndicator color="#fff" /> : <Text style={s.btnText}>{password ? "Repair missing photos" : "Enter your password to repair"}</Text>}
            </TouchableOpacity>
            {rc ? (
              <Text style={[s.body, { marginTop: 8 }]} testID="pr-run-result">
                {run.status} · back with same file {rc.restored_same_key} · back with new file {rc.restored_new_key} · failed {rc.failed} · no link {rc.no_source} · products updated {rc.products_updated}
              </Text>
            ) : null}
            {(run?.failures || []).slice(0, 5).map((f: any) => <Text key={f.key} style={s.body}>• {f.reason}: {f.source}</Text>)}
            {run?.status === "completed" && rc?.products_updated && !run?.rolled_back ? (
              <TouchableOpacity onPress={rollback} style={[s.btnGhost, { borderColor: "#B3261E" }]} testID="pr-rollback"><Text style={[s.btnGhostText, { color: "#B3261E" }]}>Roll back changed links</Text></TouchableOpacity>
            ) : null}
          </View>
        ) : null}
        <Text style={s.body}>Photos without an original link come back by restoring the photo backup pack in Reset Centre → Restore.</Text>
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
