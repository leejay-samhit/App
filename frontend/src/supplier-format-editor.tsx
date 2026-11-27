/**
 * Supplier format editor (Nov 2026) — upload a sample, review the detected
 * fields and the suggested mapping, fix what's wrong, save, test.
 * Suggestions that aren't an exact match must be confirmed by tapping ✓.
 */
import React, { useState } from "react";
import { View, Text, StyleSheet, TouchableOpacity, TextInput, ActivityIndicator } from "react-native";
import { Feather } from "@expo/vector-icons";
import * as DocumentPicker from "expo-document-picker";
import { api, formatApiError } from "./api";
import { colors, radii } from "./theme";
import { notify } from "./notify";
import { fileSize, readPiece } from "./chunk-upload";

const LABELS: Record<string, string> = {
  supplier_product_id: "Supplier Product ID", supplier_sku: "Supplier SKU", name: "Product Name", description: "Description",
  brand: "Brand", category: "Category", sub_category: "Subcategory", mrp: "MRP", selling_price: "Selling Price",
  purchase_price: "Purchase Price", gst_percent: "GST %", hsn_code: "HSN Code", stock: "Stock Quantity", unit: "Unit",
  images: "Product Images", barcode: "Barcode", variants: "Variants", size: "Size", colour: "Colour", weight: "Weight",
  dimensions: "Dimensions", attributes: "Attributes", warranty: "Warranty", manufacturing_details: "Manufacturing Details",
  expiry_date: "Expiry Date",
};
export const fieldLabel = (k: string) => LABELS[k] || k;

type Props = {
  base: string;                       // "/vendor/me/supplier-formats" | "/admin/supplier-formats"
  formatId?: string;                  // set → creates a new VERSION of this format
  admin?: boolean;
  onSaved: (detail: any) => void;
  onCancel: () => void;
};

export function SupplierFormatEditor({ base, formatId, admin, onSaved, onCancel }: Props) {
  const [busy, setBusy] = useState("");
  const [sample, setSample] = useState<any>(null);
  const [mapping, setMapping] = useState<Record<string, string>>({});
  const [unconfirmed, setUnconfirmed] = useState<Set<string>>(new Set());
  const [mandatory, setMandatory] = useState<Set<string>>(new Set());
  const [openKey, setOpenKey] = useState<string | null>(null);
  const [supplier, setSupplier] = useState("");
  const [name, setName] = useState("");
  const [vendorId, setVendorId] = useState("");

  const pick = async () => {
    try {
      const res = await DocumentPicker.getDocumentAsync({ type: ["application/json", "text/csv", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", "*/*"], copyToCacheDirectory: true });
      if (res.canceled || !res.assets?.[0]) return;
      const a: any = res.assets[0];
      const f = { uri: a.uri, name: a.name || "sample", size: await fileSize(a), file: a.file };
      if (!f.size) throw new Error("The file is empty.");
      if (f.size > 5 * 1024 * 1024) throw new Error("Sample files must be 5 MB or smaller — a few hundred rows is enough.");
      setBusy("Reading the sample…");
      const data = await readPiece(f, 0, f.size);
      const { data: s } = await api.post<any>(`${base}/samples`, { filename: f.name, data, ...(admin && vendorId.trim() ? { vendor_id: vendorId.trim() } : {}) });
      const m: Record<string, string> = {};
      const unc = new Set<string>();
      Object.entries<any>(s.suggestions || {}).forEach(([k, v]) => { m[k] = v.source; if (!v.confirmed) unc.add(k); });
      setSample(s); setMapping(m); setUnconfirmed(unc);
      setMandatory(new Set((s.targets || []).filter((t: any) => t.core_mandatory).map((t: any) => t.key)));
    } catch (e: any) { notify("Sample not accepted", formatApiError(e) || e?.message); } finally { setBusy(""); }
  };

  const save = async () => {
    if (unconfirmed.size) { notify("Check the suggestions", `Confirm or change: ${[...unconfirmed].map(fieldLabel).join(", ")}`); return; }
    if (!formatId && (supplier.trim().length < 2 || name.trim().length < 2)) { notify("Missing names", "Enter the supplier name and a format name."); return; }
    setBusy("Saving…");
    try {
      const body = { sample_id: sample.id, mapping, mandatory: [...mandatory], supplier_name: supplier.trim(), format_name: name.trim(),
        ...(admin && vendorId.trim() ? { vendor_id: vendorId.trim() } : {}) };
      const { data } = formatId ? await api.post<any>(`${base}/${formatId}/versions`, body) : await api.post<any>(base, body);
      onSaved(data);
    } catch (e) { notify("Couldn't save", formatApiError(e)); } finally { setBusy(""); }
  };

  const fields: any[] = sample?.fields || [];
  return (
    <View style={s.card} testID="sf-editor">
      <Text style={s.title}>{formatId ? "New version" : "New supplier format"}</Text>
      {!sample ? (
        <>
          <Text style={s.body}>Upload a sample file from your supplier (JSON, CSV or Excel .xlsx, up to 5 MB). We detect its columns and suggest how each one maps to a Slangcart product field.</Text>
          {admin && !formatId ? (
            <TextInput value={vendorId} onChangeText={setVendorId} placeholder="Vendor ID (leave empty = all vendors)" placeholderTextColor={colors.textMuted} style={s.input} testID="sf-vendor-id" />
          ) : null}
          <TouchableOpacity disabled={!!busy} onPress={pick} style={[s.btn, !!busy && s.dim]} testID="sf-pick-sample">
            <Feather name="upload" size={16} color="#fff" /><Text style={s.btnText}>Upload supplier sample</Text>
          </TouchableOpacity>
        </>
      ) : (
        <>
          <Text style={s.body}>{sample.filename} · {String(sample.file_type).toUpperCase()} · {sample.total_rows} rows · {fields.length} fields{sample.items_path ? ` · records under "${sample.items_path}"` : ""}</Text>
          {!formatId ? (
            <>
              <TextInput value={supplier} onChangeText={setSupplier} placeholder="Supplier name" placeholderTextColor={colors.textMuted} style={s.input} testID="sf-supplier" />
              <TextInput value={name} onChangeText={setName} placeholder="Format name (e.g. Daily price list)" placeholderTextColor={colors.textMuted} style={s.input} testID="sf-name" />
            </>
          ) : null}
          <Text style={s.section}>FIELD MAPPING</Text>
          {(sample.targets || []).map((t: any) => {
            const src = mapping[t.key];
            const sug = sample.suggestions?.[t.key];
            const needs = unconfirmed.has(t.key);
            return (
              <View key={t.key} style={s.mapRow}>
                <View style={s.mapHead}>
                  <TouchableOpacity onPress={() => setOpenKey(openKey === t.key ? null : t.key)} style={s.mapTap} testID={`sf-map-${t.key}`}>
                    <View style={{ flex: 1 }}>
                      <Text style={s.mapTarget}>{fieldLabel(t.key)}{mandatory.has(t.key) ? " *" : ""}</Text>
                      <Text style={[s.mapSrc, !src && { color: colors.textMuted }]} numberOfLines={1}>{src ? `← ${src}` : "Not mapped"}</Text>
                    </View>
                    {sug && src === sug.source ? <Text style={[s.badge, sug.confidence === "high" ? s.badgeOk : s.badgeWarn]}>{sug.confidence}</Text> : null}
                  </TouchableOpacity>
                  {needs ? (
                    <TouchableOpacity onPress={() => setUnconfirmed((u) => { const n = new Set(u); n.delete(t.key); return n; })} style={s.confirm} testID={`sf-confirm-${t.key}`}>
                      <Feather name="check" size={16} color="#fff" />
                    </TouchableOpacity>
                  ) : null}
                </View>
                {openKey === t.key ? (
                  <View style={s.options}>
                    {[{ path: "" }, ...fields].map((f: any) => (
                      <TouchableOpacity key={f.path || "_none"} onPress={() => {
                        const owner = f.path ? Object.keys(mapping).find((k) => k !== t.key && mapping[k] === f.path) : undefined;
                        if (owner) notify("Moved", `'${f.path}' now fills ${fieldLabel(t.key)} instead of ${fieldLabel(owner)} — a column can feed only one field.`);
                        setMapping((m) => { const n = { ...m }; if (owner) delete n[owner]; if (f.path) n[t.key] = f.path; else delete n[t.key]; return n; });
                        setUnconfirmed((u) => { const n = new Set(u); n.delete(t.key); return n; }); setOpenKey(null);
                      }} style={s.option} testID={`sf-opt-${t.key}-${f.path || "none"}`}>
                        <Text style={[s.optText, src === f.path && { color: colors.primary, fontWeight: "800" }]} numberOfLines={1}>
                          {f.path ? `${f.path}  ·  ${f.kind}${f.example ? `  ·  e.g. ${f.example}` : ""}` : "Not mapped"}
                        </Text>
                        {f.path && Object.keys(mapping).some((k) => k !== t.key && mapping[k] === f.path) ? (
                          <Text style={[s.optText, { color: colors.textMuted, fontSize: 11.5 }]}>
                            used by {fieldLabel(Object.keys(mapping).find((k) => k !== t.key && mapping[k] === f.path) as string)}
                          </Text>
                        ) : null}
                      </TouchableOpacity>
                    ))}
                    {!t.core_mandatory ? (
                      <TouchableOpacity onPress={() => setMandatory((m) => { const n = new Set(m); if (n.has(t.key)) n.delete(t.key); else n.add(t.key); return n; })} style={s.option} testID={`sf-required-${t.key}`}>
                        <Text style={s.optText}>{mandatory.has(t.key) ? "☑" : "☐"} Required in every row</Text>
                      </TouchableOpacity>
                    ) : null}
                  </View>
                ) : null}
              </View>
            );
          })}
          {busy ? <ActivityIndicator color={colors.primary} style={{ marginTop: 10 }} /> : (
            <TouchableOpacity onPress={save} style={s.btn} testID="sf-save"><Feather name="save" size={16} color="#fff" /><Text style={s.btnText}>Save mapping</Text></TouchableOpacity>
          )}
        </>
      )}
      {busy && !sample ? <View style={s.row}><ActivityIndicator color={colors.primary} /><Text style={s.body}>{busy}</Text></View> : null}
      <TouchableOpacity onPress={onCancel} style={s.btnGhost} testID="sf-cancel"><Text style={s.btnGhostText}>Cancel</Text></TouchableOpacity>
    </View>
  );
}

export const sfStyles = StyleSheet.create({
  card: { backgroundColor: colors.surface, borderRadius: radii.card, padding: 16, marginBottom: 12, borderWidth: 1, borderColor: colors.border },
  title: { fontSize: 16, fontWeight: "800", color: colors.textMain, marginBottom: 6 },
  body: { fontSize: 13, color: colors.textMuted, lineHeight: 19, marginBottom: 6 },
  section: { fontSize: 12, fontWeight: "800", color: colors.textMuted, marginTop: 12, marginBottom: 6, letterSpacing: 0.5 },
  input: { minHeight: 48, borderWidth: 1, borderColor: colors.border, borderRadius: radii.button, paddingHorizontal: 12, color: colors.textMain, marginTop: 8, backgroundColor: colors.bg },
  btn: { flexDirection: "row", gap: 8, alignItems: "center", justifyContent: "center", minHeight: 48, borderRadius: radii.button, backgroundColor: colors.primary, marginTop: 10 },
  btnText: { color: "#fff", fontWeight: "800" },
  btnGhost: { flexDirection: "row", gap: 8, alignItems: "center", justifyContent: "center", minHeight: 48, borderRadius: radii.button, borderWidth: 1, borderColor: colors.primary, marginTop: 10 },
  btnGhostText: { color: colors.primary, fontWeight: "800" },
  dim: { opacity: 0.5 },
  row: { flexDirection: "row", alignItems: "center", gap: 8, marginTop: 10 },
  mapRow: { borderBottomWidth: 1, borderBottomColor: colors.border },
  mapHead: { flexDirection: "row", alignItems: "center", gap: 8, minHeight: 52, paddingVertical: 6 },
  mapTap: { flex: 1, flexDirection: "row", alignItems: "center", gap: 8, minHeight: 44 },
  mapTarget: { fontSize: 13.5, fontWeight: "700", color: colors.textMain },
  mapSrc: { fontSize: 12.5, color: colors.primary, marginTop: 2 },
  badge: { fontSize: 11, fontWeight: "800", paddingHorizontal: 8, paddingVertical: 3, borderRadius: 10, overflow: "hidden" },
  badgeOk: { backgroundColor: colors.bg, color: colors.textMuted },
  badgeWarn: { backgroundColor: "#FFF4E5", color: "#9A5B00" },
  confirm: { width: 44, height: 44, borderRadius: 22, backgroundColor: colors.primary, alignItems: "center", justifyContent: "center" },
  options: { paddingBottom: 8 },
  option: { minHeight: 44, justifyContent: "center", paddingHorizontal: 8 },
  optText: { fontSize: 12.5, color: colors.textMain },
});
const s = sfStyles;
