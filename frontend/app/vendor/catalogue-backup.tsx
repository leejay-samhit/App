/**
 * Vendor → Catalogue backup & restore (Phase 4A).
 *
 * Download every product this shop sells into ONE .json file, then upload
 * that file from another vendor login to recreate the whole catalogue there
 * (photos, variants, specs, stock, price) — after which everything is
 * editable / deletable like any other product.
 *
 * Both directions are CHUNKED: product docs carry base64 photos, so a single
 * request with 200 SKUs is tens of MB and the edge proxy drops it. We page
 * through 10 at a time and show real progress.
 */
import React, { useCallback, useState } from "react";
import {
  View, Text, StyleSheet, ScrollView, TouchableOpacity, ActivityIndicator,
} from "react-native";
import { SafeAreaView } from "react-native-safe-area-context";
import { Feather } from "@expo/vector-icons";
import { useRouter } from "expo-router";
import * as DocumentPicker from "expo-document-picker";
import * as FileSystem from "expo-file-system/legacy";
import { Platform } from "react-native";

import { api, formatApiError, friendlyError } from "../../src/api";
import { colors, radii, spacing } from "../../src/theme";
import { downloadText } from "../../src/download";
import { notify } from "../../src/notify";

const EXPORT_FORMAT = "slangcart.vendor-catalogue";
const EXPORT_PAGE = 10;   // products per export request
const IMPORT_PAGE = 5;    // products per import request

type Parsed = { products: any[]; vendorEmail?: string; exportedAt?: string; format?: string; version?: number };
type Check = { version: number; migrations: string[]; valid: number; willUpdate: number;
  failed: { index: number; name: string; errors: string[] }[]; warnings: number };

export default function VendorCatalogueBackup() {
  const router = useRouter();
  const [busy, setBusy] = useState<"" | "export" | "import">("");
  const [progress, setProgress] = useState("");
  const [parsed, setParsed] = useState<Parsed | null>(null);
  const [result, setResult] = useState<string>("");
  const [check, setCheck] = useState<Check | null>(null);

  // ── Download ────────────────────────────────────────────────────────────
  const onExport = useCallback(async () => {
    setBusy("export"); setResult(""); setProgress("Starting…");
    try {
      const all: any[] = [];
      let offset = 0;
      let meta: any = null;
      // eslint-disable-next-line no-constant-condition
      while (true) {
        const r = await api.get<any>("/vendor/me/catalogue/export", { params: { offset, limit: EXPORT_PAGE, version: 2 } });
        const d = r.data || {};
        meta = meta || d;
        all.push(...(d.products || []));
        setProgress(`Packing ${all.length} of ${d.total || all.length} products…`);
        if (!d.has_more) break;
        offset += EXPORT_PAGE;
      }
      if (all.length === 0) {
        notify("Nothing to back up", "You don't have any products yet.");
        return;
      }
      const file = {
        format: EXPORT_FORMAT,
        version: meta?.version || 2,
        exported_at: meta?.exported_at || new Date().toISOString(),
        tax_basis: "gst_inclusive",
        vendor: meta?.vendor || null,
        count: all.length,
        products: all,
      };
      const stamp = new Date().toISOString().slice(0, 10);
      const res = await downloadText({
        filename: `slangcart-catalogue-${stamp}.json`,
        content: JSON.stringify(file),
        mimeType: "application/json",
      });
      if (res.ok) setResult(`✅ Backed up ${all.length} product${all.length === 1 ? "" : "s"}.`);
    } catch (e) {
      notify("Backup failed", formatApiError(e));
    } finally { setBusy(""); setProgress(""); }
  }, []);

  // ── Pick a file ─────────────────────────────────────────────────────────
  const onPickFile = useCallback(async () => {
    setResult("");
    try {
      const res = await DocumentPicker.getDocumentAsync({
        type: ["application/json", "text/plain", "*/*"],
        copyToCacheDirectory: true,
        multiple: false,
      });
      if (res.canceled) return;
      const asset = res.assets?.[0];
      if (!asset) return;
      let text = "";
      if (Platform.OS === "web") {
        // On web the picker hands back a real File object (and a blob: uri).
        const f: any = (asset as any).file;
        text = f?.text ? await f.text() : await (await fetch(asset.uri)).text();
      } else {
        text = await FileSystem.readAsStringAsync(asset.uri);
      }
      const json = JSON.parse(text);
      const products = Array.isArray(json?.products) ? json.products : Array.isArray(json) ? json : null;
      if (!products) throw new Error("This file doesn't look like a Slangcart catalogue backup.");
      if (json?.format && json.format !== EXPORT_FORMAT) {
        throw new Error(`Unexpected file type: ${json.format}`);
      }
      const p: Parsed = {
        products,
        vendorEmail: json?.vendor?.email,
        exportedAt: json?.exported_at,
        format: json?.format,
        version: json?.version,
      };
      setParsed(p); setCheck(null);
      // Nov 2026 — check the whole file on the server before anything is
      // written: version, migrations, and every record's errors.
      setBusy("import"); setProgress("Checking file…");
      const agg: Check = { version: 1, migrations: [], valid: 0, willUpdate: 0, failed: [], warnings: 0 };
      for (let i = 0; i < products.length; i += IMPORT_PAGE) {
        const r = await api.post<any>("/vendor/me/catalogue/validate", {
          format: p.format, version: p.version, products: products.slice(i, i + IMPORT_PAGE),
        });
        agg.version = r.data.version; agg.migrations = r.data.migrations || [];
        agg.valid += r.data.valid; agg.willUpdate += r.data.will_update;
        agg.warnings += (r.data.warnings || []).length;
        (r.data.failed || []).forEach((f: any) => agg.failed.push({ ...f, index: f.index + i }));
        setProgress(`Checking ${Math.min(i + IMPORT_PAGE, products.length)} of ${products.length}…`);
      }
      setCheck(agg);
    } catch (e: any) {
      notify("Couldn't read the file", formatApiError(e) || friendlyError(e, "Please pick a .json backup file."));
      setParsed(null);
    } finally { setBusy(""); setProgress(""); }
  }, []);

  // ── Restore ─────────────────────────────────────────────────────────────
  const runImport = useCallback(async (mode: "merge" | "replace") => {
    if (!parsed) return;
    setBusy("import"); setResult(""); setProgress("Starting…");
    let created = 0; let wiped = 0; let updatedCount = 0; const skipped: string[] = [];
    let dupes = 0; let failedCount = 0;
    let imgOk = 0; let imgFail = 0; let imgDeferred = 0;
    const imgReasons: string[] = [];
    // One id for the whole file. The server stamps every row it creates or
    // updates with it and never matches a stamped row again, so a product
    // name that appears in two different chunks keeps both of its rows.
    const restoreSession = `${Date.now()}-${Math.random().toString(36).slice(2, 10)}`;
    try {
      for (let i = 0; i < parsed.products.length; i += IMPORT_PAGE) {
        const chunk = parsed.products.slice(i, i + IMPORT_PAGE);
        const r = await api.post<any>("/vendor/me/catalogue/import", {
          products: chunk,
          format: parsed.format,
          version: parsed.version,
          mode,
          first_chunk: i === 0,
          restore_session: restoreSession,
        });
        created += Number(r.data?.created || 0);
        updatedCount += Number(r.data?.updated || 0);
        wiped += Number(r.data?.wiped || 0);
        dupes += Number(r.data?.skipped_duplicates || 0);
        failedCount += (r.data?.failed || []).length;
        skipped.push(...(r.data?.skipped || []));
        imgOk += Number(r.data?.images_imported || 0);
        imgFail += Number(r.data?.images_failed || 0);
        imgDeferred += Number(r.data?.images_deferred || 0);
        (r.data?.image_failures || []).forEach((f: any) => {
          if (imgReasons.length < 6 && f?.url) {
            imgReasons.push(`${f.product ? `${f.product}: ` : ""}${f.reason || "couldn't be fetched"}`);
          }
        });
        setProgress(`Restoring ${Math.min(i + IMPORT_PAGE, parsed.products.length)} of ${parsed.products.length}…`);
      }
      const lines = [
        created || !updatedCount ? `✅ Restored ${created} product${created === 1 ? "" : "s"} as hidden drafts.` : "",
        // Jun 2026 — restoring the same file twice updates the matching
        // product instead of creating a second copy of it.
        updatedCount ? `🔁 Updated ${updatedCount} product${updatedCount === 1 ? " that was" : "s that were"} already in this shop.` : "",
        wiped ? `🗑 Removed ${wiped} existing product${wiped === 1 ? "" : "s"}.` : "",
        // Jun 2026 — photos are counted separately from products so a
        // silent image loss can't hide behind a green product count.
        (imgOk || imgFail || imgDeferred)
          ? `🖼 Photos saved permanently: ${imgOk}` +
            (imgFail ? ` · couldn't fetch: ${imgFail}` : "") +
            (imgDeferred ? ` · ${imgDeferred} still downloading in the background` : "")
          : "",
        ...imgReasons.map((r) => `   ⚠️ ${r}`),
        dupes ? `♻️ ${dupes} duplicate${dupes === 1 ? "" : "s"} in the file skipped.` : "",
        failedCount ? `❌ ${failedCount} record${failedCount === 1 ? "" : "s"} failed checks and ${failedCount === 1 ? "was" : "were"} not imported.` : "",
        skipped.length ? `⚠️ Skipped ${skipped.length}: ${skipped.slice(0, 3).join(", ")}${skipped.length > 3 ? "…" : ""}` : "",
        "Open Products to edit price / stock. An admin publishes them to the shop.",
      ].filter(Boolean);
      setResult(lines.join("\n"));
      setParsed(null);
    } catch (e) {
      notify("Restore failed", formatApiError(e));
    } finally { setBusy(""); setProgress(""); }
  }, [parsed]);

  const confirmImport = useCallback((mode: "merge" | "replace") => {
    if (!parsed) return;
    if (mode === "merge") { runImport("merge"); return; }
    notify(
      "Replace my catalogue?",
      "Every product currently in this shop will be deleted first, then the backup is restored. This can't be undone.",
      [
        { text: "Cancel", style: "cancel" },
        { text: "Delete & restore", style: "destructive", onPress: () => runImport("replace") },
      ],
    );
  }, [parsed, runImport]);

  return (
    <SafeAreaView style={styles.safe} edges={["top"]}>
      <View style={styles.header}>
        <TouchableOpacity onPress={() => router.back()} style={styles.iconBtn} testID="backup-back">
          <Feather name="arrow-left" size={20} color={colors.textMain} />
        </TouchableOpacity>
        <Text style={styles.title}>Catalogue backup</Text>
      </View>

      <ScrollView contentContainerStyle={{ padding: spacing.screen, paddingBottom: 60 }}>
        {/* Download */}
        <View style={styles.card}>
          <View style={styles.cardHead}>
            <Feather name="download-cloud" size={18} color={colors.primary} />
            <Text style={styles.cardTitle}>Download my catalogue</Text>
          </View>
          <Text style={styles.cardBody}>
            Saves every product — photos, sizes, specs, price and stock — into one
            .json file you can keep or move to another shop login.
          </Text>
          <TouchableOpacity
            onPress={onExport}
            disabled={!!busy}
            style={[styles.primaryBtn, !!busy && { opacity: 0.5 }]}
            testID="catalogue-export"
          >
            {busy === "export"
              ? <ActivityIndicator color={colors.primaryFg} size="small" />
              : <Feather name="download" size={16} color={colors.primaryFg} />}
            <Text style={styles.primaryBtnText}>{busy === "export" ? "Packing…" : "Download backup"}</Text>
          </TouchableOpacity>
        </View>

        {/* Nov 2026 — imports now go through the verification gateway */}
        <TouchableOpacity onPress={() => router.push("/vendor/json-import" as any)} style={styles.card} testID="catalogue-open-gateway">
          <View style={styles.cardHead}>
            <Feather name="shield" size={18} color={colors.primary} />
            <Text style={[styles.cardTitle, { flex: 1 }]}>Import a catalogue file</Text>
            <Feather name="chevron-right" size={18} color={colors.textMuted} />
          </View>
          <Text style={styles.cardBody}>
            Upload once — the server checks the file, an admin approves it and you confirm.
            It keeps running even if you close the app.
          </Text>
        </TouchableOpacity>

        {/* Restore */}
        <View style={[styles.card, { display: "none" }]}>
          <View style={styles.cardHead}>
            <Feather name="upload-cloud" size={18} color={colors.primary} />
            <Text style={styles.cardTitle}>Restore into this shop</Text>
          </View>
          <Text style={styles.cardBody}>
            Pick a backup file to recreate those products here. They arrive as
            hidden drafts so you can fix price and quantity first; an admin
            publishes them to the shop.
          </Text>
          <TouchableOpacity
            onPress={onPickFile}
            disabled={!!busy}
            style={[styles.secondaryBtn, !!busy && { opacity: 0.5 }]}
            testID="catalogue-pick"
          >
            <Feather name="file-plus" size={16} color={colors.primary} />
            <Text style={styles.secondaryBtnText}>{parsed ? "Choose a different file" : "Choose backup file"}</Text>
          </TouchableOpacity>

          {parsed ? (
            <View style={styles.pickedBox} testID="catalogue-picked">
              <Text style={styles.pickedTitle}>{parsed.products.length} product{parsed.products.length === 1 ? "" : "s"} in this file</Text>
              {parsed.vendorEmail ? <Text style={styles.pickedMeta}>From: {parsed.vendorEmail}</Text> : null}
              {parsed.exportedAt ? <Text style={styles.pickedMeta}>Taken: {new Date(parsed.exportedAt).toLocaleString()}</Text> : null}
              {check ? (
                <View style={styles.checkBox} testID="catalogue-check">
                  <Text style={styles.pickedMeta}>
                    Format version {check.version}{check.migrations.length ? ` · upgraded ${check.migrations.join(", ")}` : ""}
                  </Text>
                  <Text style={[styles.pickedMeta, { color: colors.success }]}>
                    ✓ {check.valid} ready{check.willUpdate ? ` (${check.willUpdate} will update existing)` : ""}
                  </Text>
                  {check.warnings ? <Text style={styles.pickedMeta}>⚠️ {check.warnings} with notes (shown after restore)</Text> : null}
                  {check.failed.length ? (
                    <>
                      <Text style={[styles.pickedMeta, { color: colors.error }]}>✕ {check.failed.length} will be skipped:</Text>
                      {check.failed.slice(0, 5).map((f) => (
                        <Text key={f.index} style={[styles.pickedMeta, { color: colors.error }]} numberOfLines={2}>
                          #{f.index + 1} {f.name}: {f.errors.join("; ")}
                        </Text>
                      ))}
                    </>
                  ) : null}
                </View>
              ) : null}
              <View style={styles.modeRow}>
                <TouchableOpacity
                  onPress={() => confirmImport("merge")}
                  disabled={!!busy}
                  style={[styles.modeBtn, !!busy && { opacity: 0.5 }]}
                  testID="catalogue-merge"
                >
                  <Feather name="plus-circle" size={15} color={colors.primary} />
                  <Text style={styles.modeBtnTitle}>Merge</Text>
                  <Text style={styles.modeBtnHint}>Add to what I already have</Text>
                </TouchableOpacity>
                <TouchableOpacity
                  onPress={() => confirmImport("replace")}
                  disabled={!!busy}
                  style={[styles.modeBtn, styles.modeBtnDanger, !!busy && { opacity: 0.5 }]}
                  testID="catalogue-replace"
                >
                  <Feather name="refresh-cw" size={15} color="#B3261E" />
                  <Text style={[styles.modeBtnTitle, { color: "#B3261E" }]}>Replace</Text>
                  <Text style={styles.modeBtnHint}>Wipe my products, then restore</Text>
                </TouchableOpacity>
              </View>
            </View>
          ) : null}
        </View>

        {busy ? (
          <View style={styles.progressRow}>
            <ActivityIndicator color={colors.primary} size="small" />
            <Text style={styles.progressText}>{progress}</Text>
          </View>
        ) : null}

        {result ? (
          <View style={styles.resultBox} testID="catalogue-result">
            <Text style={styles.resultText}>{result}</Text>
          </View>
        ) : null}
      </ScrollView>
    </SafeAreaView>
  );
}

const styles = StyleSheet.create({
  checkBox: { marginTop: 8, paddingTop: 8, borderTopWidth: StyleSheet.hairlineWidth, borderTopColor: colors.border, gap: 2 },
  safe: { flex: 1, backgroundColor: colors.background },
  header: {
    flexDirection: "row", alignItems: "center", gap: 6,
    paddingHorizontal: spacing.screen, paddingVertical: 12,
    borderBottomWidth: 1, borderBottomColor: colors.border, backgroundColor: colors.surface,
  },
  iconBtn: { width: 44, height: 44, alignItems: "center", justifyContent: "center" },
  title: { fontSize: 17, fontWeight: "800", color: colors.textMain },
  card: {
    backgroundColor: colors.surface, borderRadius: radii.card, borderWidth: 1,
    borderColor: colors.border, padding: 14, marginBottom: 14,
  },
  cardHead: { flexDirection: "row", alignItems: "center", gap: 8, marginBottom: 6 },
  cardTitle: { fontSize: 15, fontWeight: "800", color: colors.textMain },
  cardBody: { fontSize: 12.5, color: colors.textMuted, lineHeight: 18, marginBottom: 12 },
  primaryBtn: {
    flexDirection: "row", alignItems: "center", justifyContent: "center", gap: 8,
    backgroundColor: colors.primary, borderRadius: radii.button, minHeight: 46,
  },
  primaryBtnText: { color: colors.primaryFg, fontWeight: "800", fontSize: 14 },
  secondaryBtn: {
    flexDirection: "row", alignItems: "center", justifyContent: "center", gap: 8,
    backgroundColor: colors.surfaceMuted, borderRadius: radii.button, minHeight: 46,
    borderWidth: 1, borderColor: colors.border,
  },
  secondaryBtnText: { color: colors.primary, fontWeight: "800", fontSize: 14 },
  pickedBox: {
    marginTop: 12, padding: 12, borderRadius: radii.card,
    backgroundColor: colors.surfaceMuted, borderWidth: 1, borderColor: colors.border,
  },
  pickedTitle: { fontSize: 14, fontWeight: "800", color: colors.textMain },
  pickedMeta: { fontSize: 11.5, color: colors.textMuted, marginTop: 2 },
  modeRow: { flexDirection: "row", gap: 10, marginTop: 12 },
  modeBtn: {
    flex: 1, alignItems: "center", gap: 2, paddingVertical: 12, paddingHorizontal: 8,
    backgroundColor: colors.surface, borderRadius: radii.card,
    borderWidth: 1, borderColor: colors.border, minHeight: 48,
  },
  modeBtnDanger: { borderColor: "#F3C9C5" },
  modeBtnTitle: { fontSize: 13, fontWeight: "800", color: colors.primary },
  modeBtnHint: { fontSize: 10.5, color: colors.textMuted, textAlign: "center" },
  progressRow: { flexDirection: "row", alignItems: "center", gap: 8, paddingVertical: 8 },
  progressText: { fontSize: 12.5, color: colors.textMuted },
  resultBox: {
    padding: 12, borderRadius: radii.card, backgroundColor: colors.brand100,
    borderWidth: 1, borderColor: colors.border,
  },
  resultText: { fontSize: 12.5, color: colors.textMain, lineHeight: 19 },
});
