/**
 * Import result report (Nov 2026) — one primary outcome per row, rows by
 * outcome, and CSV / Excel / JSON downloads. Shared by the vendor and admin
 * screens; the server checks who may read which import.
 */
import React, { useCallback, useEffect, useState } from "react";
import { View, Text, StyleSheet, TouchableOpacity, ActivityIndicator } from "react-native";
import { api, formatApiError } from "./api";
import { colors, radii } from "./theme";
import { notify } from "./notify";
import { downloadServerFile } from "./download";
import { ProductImage } from "./product-image";

const OUTCOMES: [string, string][] = [
  ["new", "New"], ["updated", "Updated"], ["unchanged", "Unchanged"], ["rejected", "Rejected"],
  ["duplicate", "Duplicate"], ["pending_review", "Pending review"], ["error", "Error"],
];
const MIME: Record<string, string> = {
  csv: "text/csv", json: "application/json",
  xlsx: "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
};

export function ImportReport({ job, base }: { job: any; base: string }) {
  const pr = job.progress || {};
  const [tab, setTab] = useState<string | null>(null);
  const [rows, setRows] = useState<any[]>([]);
  const [total, setTotal] = useState(0);
  const [loading, setLoading] = useState(false);
  const [saving, setSaving] = useState("");

  const load = useCallback(async (status: string, skip = 0) => {
    setLoading(true);
    try {
      const { data } = await api.get<any>(`${base}/${job.id}/records?status=${status}&skip=${skip}&limit=50`);
      setRows((r) => (skip ? [...r, ...data.records] : data.records));
      setTotal(data.total);
    } catch (e) { notify("Couldn't load rows", formatApiError(e)); } finally { setLoading(false); }
  }, [base, job.id]);
  useEffect(() => { if (tab) load(tab); }, [tab, load]);

  const download = async (fmt: string) => {
    setSaving(fmt);
    try {
      await downloadServerFile({ path: `${base}/${job.id}/report?format=${fmt}`, filename: `import-${job.id.slice(0, 8)}-report.${fmt}`, mimeType: MIME[fmt] });
    } finally { setSaving(""); }
  };

  return (
    <View testID="import-report">
      <Text style={s.section}>RESULT</Text>
      <View style={s.chips}>
        {OUTCOMES.filter(([k]) => pr[k] || k === "new" || k === "updated" || k === "rejected").map(([k, label]) => (
          <TouchableOpacity key={k} onPress={() => setTab(tab === k ? null : k)} style={[s.chip, tab === k && s.chipOn]} testID={`report-tab-${k}`}>
            <Text style={[s.chipText, tab === k && s.chipTextOn]}>{label} {pr[k] || 0}</Text>
          </TouchableOpacity>
        ))}
      </View>
      {tab ? (
        <View style={{ marginTop: 6 }}>
          {rows.map((r) => (
            <View key={r.index} style={[s.row, { flexDirection: "row", gap: 10 }]}>
              <ProductImage uri={r.image_url} name={r.name} compact style={s.thumb} containerStyle={s.thumb} testID={`report-thumb-${r.index}`} />
              <View style={{ flex: 1 }}>
              <Text style={s.rowTitle} numberOfLines={1}>Row {r.index + 1} · {r.name || "—"}{r.supplier_sku ? ` · ${r.supplier_sku}` : ""}</Text>
              <Text style={s.rowMeta}>{r.image_count ? `${r.image_count} photo reference(s)` : "No photo"}{r.product_id ? ` · ${r.product_id.slice(0, 8)}` : ""}</Text>
              {r.prev_price != null || r.new_price != null ? (
                <Text style={s.rowMeta}>Price {r.prev_price ?? "—"} → {r.new_price ?? "—"} · Stock {r.prev_stock ?? "—"} → {r.new_stock ?? "—"}</Text>
              ) : null}
              {r.changed_fields?.length ? <Text style={s.rowMeta}>Changed: {r.changed_fields.join(", ")}</Text> : null}
              {r.validation_error ? <Text style={s.rowWarn}>{r.validation_error}</Text> : null}
              {r.rejection_reason && !r.validation_error ? <Text style={s.rowWarn}>{r.rejection_reason === "moderation" ? "Rejected by moderation" : r.rejection_reason}</Text> : null}
              {r.moderation_reasons?.length ? <Text style={s.rowWarn}>Moderation: {r.moderation_reasons.join("; ")}</Text> : null}
              </View>
            </View>
          ))}
          {loading ? <ActivityIndicator color={colors.primary} /> : rows.length < total ? (
            <TouchableOpacity onPress={() => load(tab, rows.length)} style={s.more} testID="report-more"><Text style={s.moreText}>Show more ({total - rows.length})</Text></TouchableOpacity>
          ) : rows.length === 0 ? <Text style={s.rowMeta}>No rows.</Text> : null}
        </View>
      ) : null}
      <Text style={s.section}>DOWNLOAD REPORT</Text>
      <View style={s.chips}>
        {[["xlsx", "Excel"], ["csv", "CSV"], ["json", "JSON"]].map(([f, label]) => (
          <TouchableOpacity key={f} disabled={!!saving} onPress={() => download(f)} style={[s.dl, !!saving && { opacity: 0.5 }]} testID={`report-download-${f}`}>
            {saving === f ? <ActivityIndicator color="#fff" size="small" /> : <Text style={s.dlText}>{label}</Text>}
          </TouchableOpacity>
        ))}
      </View>
    </View>
  );
}

const s = StyleSheet.create({
  section: { fontSize: 12, fontWeight: "800", color: colors.textMuted, marginTop: 18, marginBottom: 6, letterSpacing: 0.5 },
  chips: { flexDirection: "row", flexWrap: "wrap", gap: 8, marginBottom: 12 },
  chip: { paddingHorizontal: 12, minHeight: 44, justifyContent: "center", borderRadius: 18, borderWidth: 1, borderColor: colors.border, backgroundColor: colors.bg },
  chipOn: { backgroundColor: colors.primary, borderColor: colors.primary },
  chipText: { fontSize: 12.5, fontWeight: "700", color: colors.textMain },
  chipTextOn: { color: "#fff" },
  thumb: { width: 48, height: 48, borderRadius: 8 },
  row: { paddingVertical: 8, borderBottomWidth: 1, borderBottomColor: colors.border },
  rowTitle: { fontSize: 13, fontWeight: "700", color: colors.textMain },
  rowMeta: { fontSize: 12, color: colors.textMuted, marginTop: 2 },
  rowWarn: { fontSize: 12, color: "#B3261E", marginTop: 2 },
  more: { minHeight: 44, alignItems: "center", justifyContent: "center" },
  moreText: { color: colors.primary, fontWeight: "800" },
  dl: { flex: 1, minHeight: 44, borderRadius: radii.button, backgroundColor: colors.primary, alignItems: "center", justifyContent: "center" },
  dlText: { color: "#fff", fontWeight: "800" },
});
