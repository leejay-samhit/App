/**
 * Admin → Backup & reset (Nov 2026). Three separate, clearly explained
 * controls: Complete application backup (with a real restore test), Whole
 * application reset (guided in Reset centre) and Shop catalogue reset.
 */
import React, { useCallback, useEffect, useRef, useState } from "react";
import { ActivityIndicator, ScrollView, StyleSheet, Text, TextInput, TouchableOpacity, View } from "react-native";
import { SafeAreaView } from "react-native-safe-area-context";
import { Feather } from "@expo/vector-icons";
import { useRouter } from "expo-router";

import { api, formatApiError } from "../../src/api";
import { colors, spacing } from "../../src/theme";
import { notify } from "../../src/notify";
import { downloadPackedBackup } from "../../src/download";
import { BackupPasswordModal } from "../../src/backup-password-modal";
import { num, ui } from "../../src/image-library/ui";

const LABELS: Record<string, string> = {
  products: "Products (all vendors)", shop_categories: "Shop categories", products_master_cache: "Master catalogue cache",
  product_import_records: "Import records", catalogue_versions: "Catalogue versions", catalogue_staging: "Import staging",
  catalogue_upload_chunks: "Upload pieces", catalogue_import_jobs: "Import jobs", product_image_flags: "Photo replacement flags",
  image_library: "Image library", product_image_files: "Photo files", image_assets: "Photo links", image_originals: "Original photos", image_audit: "Photo history",
  users: "Accounts", orders: "Orders", cart_items: "Carts", transactions: "Transactions", wallet_topups: "Wallet top-ups",
  withdrawals: "Withdrawals", tickets: "Support tickets", vendor_sales: "Vendor sales", product_reviews: "Reviews", stock_movements: "Stock history",
};

function Counts({ data }: { data: Record<string, number> }) {
  return <>{Object.entries(data).map(([k, v]) => <Text key={k} style={ui.body}>• {LABELS[k] || k}: {num(v)}</Text>)}</>;
}

export default function DataSafety() {
  const router = useRouter();
  const [askPw, setAskPw] = useState(false);
  const [progress, setProgress] = useState("");
  const [job, setJob] = useState<any>(null);
  const [check, setCheck] = useState<any>(null);
  const [testPw, setTestPw] = useState("");
  const [preview, setPreview] = useState<any>(null);
  const [pin, setPin] = useState("");
  const [phrase, setPhrase] = useState("");
  const [backupOk, setBackupOk] = useState(false);
  const [busy, setBusy] = useState(false);
  const [resetResult, setResetResult] = useState<any>(null);
  const [history, setHistory] = useState<any[]>([]);
  const timer = useRef<any>(null);

  const load = useCallback(async () => {
    try {
      const [j, p, h] = await Promise.all([api.get("/admin/backup/latest-full"), api.get("/admin/system/reset-shop-catalogue/preview"), api.get("/admin/system/reset-history")]);
      setJob(j.data.job); setPreview(p.data); setHistory(h.data.items || []);
    } catch (e) { notify("Couldn't load", formatApiError(e)); }
  }, []);
  useEffect(() => { load(); return () => clearInterval(timer.current); }, [load]);

  const onBackup = async (password: string) => {
    setAskPw(false); setProgress("Starting…");
    try {
      const stamp = new Date().toISOString().slice(0, 16).replace(/[:T]/g, "-");
      const res = await downloadPackedBackup({ scope: "app", filename: `slangcart-full-backup-${stamp}.slcbak`, password, onProgress: setProgress });
      if (!res.ok) throw new Error("The backup did not finish downloading.");
      setBackupOk(true); setTestPw(password);
      notify("Backup saved", "Now run the restore test to prove the file restores.");
    } catch (e: any) { notify("Backup failed", formatApiError(e) || e?.message); } finally { setProgress(""); load(); }
  };

  const runTest = async () => {
    if (!job) return;
    try {
      const { data } = await api.post(`/admin/backup/file/jobs/${job.id}/restore-check`, { password: testPw });
      setCheck({ status: "running" });
      clearInterval(timer.current);
      timer.current = setInterval(async () => {
        const r = (await api.get(`/admin/backup/restore-checks/${data.check_id}`)).data;
        setCheck(r);
        if (r.status !== "running") { clearInterval(timer.current); load(); }
      }, 2000);
    } catch (e) { notify("Couldn't start the test", formatApiError(e)); }
  };

  const doCatalogueReset = () => notify("Clear the whole shop catalogue?",
    `${num(preview?.delete?.products)} products from every vendor are deleted.\n\nKept: the latest shop and service categories, published legal pages, the image library (${num(preview?.keep_images?.image_library)} photos), accounts, orders, carts, payments, wallets and support tickets.`, [
    { text: "Cancel", style: "cancel" },
    { text: "Clear catalogue", style: "destructive", onPress: async () => {
      setBusy(true);
      try {
        const { data } = await api.post("/admin/system/reset-shop-catalogue", { danger_pin: pin, confirm_phrase: phrase, backup_downloaded: backupOk });
        setResetResult(data); setPin(""); setPhrase(""); load();
      } catch (e) { notify("Not cleared", formatApiError(e)); } finally { setBusy(false); }
    } }]);

  const tested = job?.restore_check?.status;
  return (
    <SafeAreaView style={st.safe} edges={["top"]}>
      <View style={st.header}>
        <TouchableOpacity onPress={() => router.back()} style={st.iconBtn} testID="ds-back" accessibilityLabel="Back"><Feather name="arrow-left" size={20} color={colors.textMain} /></TouchableOpacity>
        <Text style={st.title}>Backup & reset</Text>
      </View>
      <ScrollView contentContainerStyle={{ padding: spacing.md, paddingBottom: 80 }} keyboardShouldPersistTaps="handled">
        <View style={ui.card} testID="ds-backup-card">
          <View style={ui.row}><Feather name="shield" size={18} color={colors.primary} /><Text style={ui.h2}>1 · Complete application backup</Text></View>
          <Text style={ui.body}>Every record: accounts, vendors, providers, delivery partners, products, categories, orders, carts, payments, wallets, tickets, settings, and photo links, IDs, fingerprints and details, kept exactly as stored. Photo files are not included (use Photo backup). One-time login codes are never included. The file is locked with your password.</Text>
          {job ? <Text style={[ui.body, { marginTop: 6 }]} testID="ds-last-backup">Last backup: {new Date(job.created_at).toLocaleString()} · {job.status}{job.docs_written ? ` · ${num(job.docs_written)} records` : ""} · restore test: {tested ? (tested === "passed" ? "passed ✅" : tested) : "not run"}</Text> : null}
          {progress ? <Text style={[ui.body, { marginTop: 6 }]}>{progress}</Text> : null}
          <TouchableOpacity disabled={!!progress} onPress={() => setAskPw(true)} style={[ui.btn, { marginTop: 10 }, !!progress && ui.dim]} testID="ds-backup">
            {progress ? <ActivityIndicator color="#fff" /> : <Text style={ui.btnText}>Download complete backup</Text>}
          </TouchableOpacity>
          {job?.status === "ready" ? (
            <View style={{ marginTop: 10, gap: 8 }}>
              <Text style={ui.strong}>Restore test</Text>
              <Text style={ui.body}>Restores the file into a separate test database and compares every table, every product&apos;s photo links and the image library with the live app. Live data is not touched.</Text>
              <TextInput value={testPw} onChangeText={setTestPw} secureTextEntry placeholder="The backup's password" placeholderTextColor={colors.textMuted} style={ui.input} testID="ds-test-pw" />
              <TouchableOpacity disabled={!testPw || check?.status === "running"} onPress={runTest} style={[ui.btnGhost, (!testPw || check?.status === "running") && ui.dim]} testID="ds-restore-test">
                {check?.status === "running" ? <ActivityIndicator color={colors.primary} /> : <Text style={ui.btnGhostText}>Run restore test</Text>}
              </TouchableOpacity>
              {check && check.status !== "running" ? (
                <View testID="ds-test-result">
                  <Text style={[ui.strong, { color: check.status === "passed" ? colors.success : colors.error }]}>{check.status === "passed" ? "✅ Restore test passed" : `❌ Restore test failed${check.error ? `: ${check.error}` : ""}`}</Text>
                  {check.documents_restored != null ? <Text style={ui.body}>{num(check.documents_restored)} records in {check.collections_restored} tables restored · products {num(check.products?.restored)}/{num(check.products?.live)} · photo links identical: {check.product_image_links_identical ? "yes" : "no"} · image library {num(check.image_library?.restored)}/{num(check.image_library?.live)}</Text> : null}
                  {(check.mismatches || []).slice(0, 5).map((m: any) => <Text key={m.collection} style={ui.body}>• {m.collection}: packed {m.packed}, restored {m.restored}</Text>)}
                </View>
              ) : null}
            </View>
          ) : null}
        </View>

        <View style={[ui.card, { borderColor: colors.error }]} testID="ds-whole-card">
          <View style={ui.row}><Feather name="alert-octagon" size={18} color={colors.error} /><Text style={ui.h2}>2 · Whole application reset</Text></View>
          <Text style={ui.body}>Deletes everything — all accounts except the super admin login, every order, payment, wallet, product and every photo with its library records. Settings, branding and the pincode list stay. A new catalogue JSON can bring products and photos back afterwards.</Text>
          <TouchableOpacity onPress={() => router.push("/admin/reset-center" as any)} style={[ui.btnGhost, { borderColor: colors.error, marginTop: 10 }]} testID="ds-whole">
            <Text style={[ui.btnGhostText, { color: colors.error }]}>Open guided reset (backup first)</Text>
          </TouchableOpacity>
        </View>

        <View style={[ui.card, { borderColor: "#B26A00" }]} testID="ds-catalogue-card">
          <View style={ui.row}><Feather name="shopping-bag" size={18} color="#B26A00" /><Text style={ui.h2}>3 · Shop catalogue reset</Text></View>
          <Text style={ui.strong}>Deleted</Text>
          {preview ? <Counts data={preview.delete} /> : <ActivityIndicator color={colors.primary} />}
          {preview ? <Text style={ui.body}>• Product picks in {num(preview.layout_blocks_emptied)} home-page blocks are emptied (blocks stay)</Text> : null}
          <View style={st.keep}>
            <Text style={[ui.strong, { color: colors.success }]}>✅ Kept — the image library stays</Text>
            {preview ? <Counts data={preview.keep_images} /> : null}
            <Text style={[ui.strong, { color: colors.success, marginTop: 6 }]}>✅ Kept — operations</Text>
            {preview ? <Counts data={preview.keep_operational} /> : null}
          </View>
          <Text style={ui.body}>Re-import your latest catalogue JSON afterwards: photo links already in the library are reused, not downloaded again.</Text>
          <TouchableOpacity onPress={() => setBackupOk(!backupOk)} style={[ui.row, { minHeight: 44 }]} testID="ds-backup-confirm">
            <Feather name={backupOk ? "check-square" : "square"} size={18} color={backupOk ? colors.primary : colors.textMuted} />
            <Text style={[ui.body, { flex: 1 }]}>I have downloaded a complete backup</Text>
          </TouchableOpacity>
          <TextInput value={pin} onChangeText={setPin} secureTextEntry keyboardType="number-pad" placeholder="Danger PIN" placeholderTextColor={colors.textMuted} style={[ui.input, { marginBottom: 8 }]} testID="ds-pin" />
          <TextInput value={phrase} onChangeText={setPhrase} autoCapitalize="characters" placeholder='Type "RESET SHOP"' placeholderTextColor={colors.textMuted} style={ui.input} testID="ds-phrase" />
          <TouchableOpacity disabled={busy || !backupOk || !pin || phrase.trim().toUpperCase() !== "RESET SHOP"} onPress={doCatalogueReset}
            style={[ui.btn, { backgroundColor: "#B26A00", marginTop: 10 }, (busy || !backupOk || !pin || phrase.trim().toUpperCase() !== "RESET SHOP") && ui.dim]} testID="ds-catalogue-reset">
            {busy ? <ActivityIndicator color="#fff" /> : <Text style={ui.btnText}>Clear shop catalogue</Text>}
          </TouchableOpacity>
          {resetResult ? (
            <Text style={[ui.body, { marginTop: 8 }]} testID="ds-catalogue-result">
              Done · {num(resetResult.summary?.products)} products removed · image library {resetResult.images_intact ? "untouched ✅" : "changed ⚠️"} ({num(resetResult.images_kept?.image_library)} photos kept)
            </Text>
          ) : null}
        </View>

        {history.length ? (
          <View style={ui.card}>
            <Text style={ui.h2}>Reset history</Text>
            {history.map((h) => <Text key={h.id} style={ui.body}>• {new Date(h.at * 1000).toLocaleString()} · {h.kind === "shop_catalogue" ? "Shop catalogue" : "Whole app"} · {h.by_email}{h.backup_skipped ? " · without backup" : ""}</Text>)}
          </View>
        ) : null}
      </ScrollView>
      <BackupPasswordModal visible={askPw} onCancel={() => setAskPw(false)} onSubmit={onBackup} />
    </SafeAreaView>
  );
}

const st = StyleSheet.create({
  safe: { flex: 1, backgroundColor: colors.bg },
  header: { flexDirection: "row", alignItems: "center", gap: 8, paddingHorizontal: spacing.md, paddingVertical: 8 },
  iconBtn: { width: 44, height: 44, alignItems: "center", justifyContent: "center" },
  title: { flex: 1, fontSize: 18, fontWeight: "800", color: colors.textMain },
  keep: { backgroundColor: colors.surfaceMuted, borderRadius: 12, padding: 10, marginVertical: 8 },
});
