/** Image library → Storage: read-only inventory, photo backups, duplicate /
 *  orphan / shared reports and deletion history. Nothing is deleted here. */
import React, { useCallback, useEffect, useState } from "react";
import { ActivityIndicator, ScrollView, Text, TouchableOpacity, View } from "react-native";
import { api, formatApiError } from "../api";
import { colors } from "../theme";
import { fmtBytes, num, ui } from "./ui";

const NAMES: Record<string, string> = {
  product_image_files: "Photo files (live)", image_originals: "Original uploads", image_library: "Library records",
  image_assets: "Source links", image_audit: "Audit entries",
};

export function StorageTab() {
  const [d, setD] = useState<any>(null);
  const [err, setErr] = useState("");
  const load = useCallback(async () => {
    setErr("");
    try { const { data } = await api.get("/admin/image-library/storage"); setD(data); } catch (e) { setErr(formatApiError(e)); }
  }, []);
  useEffect(() => { load(); }, [load]);

  if (err) return (
    <View style={ui.card}><Text style={[ui.body, { color: colors.error }]} testID="storage-error">Could not load the storage report: {err}</Text>
      <TouchableOpacity onPress={load} style={[ui.btnGhost, { marginTop: 10 }]}><Text style={ui.btnGhostText}>Try again</Text></TouchableOpacity></View>
  );
  if (!d) return <ActivityIndicator color={colors.primary} style={{ marginTop: 40 }} />;
  return (
    <ScrollView contentContainerStyle={{ paddingBottom: 60 }} testID="storage-tab">
      <View style={ui.card}>
        <Text style={ui.h2}>Storage inventory</Text>
        {Object.entries(d.inventory).map(([k, v]: any) => (
          <Text key={k} style={ui.body} testID={`inv-${k}`}>{NAMES[k] || k}: {num(v.records)} · {fmtBytes(v.bytes)}</Text>
        ))}
        <Text style={ui.body}>Photos in use by products: {num(d.shared.images_in_use)} · shared by 2+ vendors: {num(d.shared.shared_across_vendors)}</Text>
      </View>
      <View style={ui.card}>
        <Text style={ui.h2}>Photo backups</Text>
        {d.photo_backups.length ? d.photo_backups.map((b: any) => (
          <Text key={b.id} style={ui.body}>{new Date(b.created_at).toLocaleString()} · {b.status} · {num(b.docs_written)} photos · {fmtBytes(b.bytes_written)}</Text>
        )) : <Text style={ui.body}>No separate photo backup yet. A data backup does not contain photo files.</Text>}
      </View>
      <View style={ui.card}>
        <Text style={ui.h2}>Duplicate report</Text>
        <Text style={ui.body}>{d.duplicate_groups.length ? `${d.duplicate_groups.length} groups of identical content found` : "No identical photos stored twice."}</Text>
        {d.duplicate_groups.map((g: any) => <Text key={g.sha256} style={ui.mono}>{g.sha256.slice(0, 16)}… × {g.count}</Text>)}
      </View>
      <View style={ui.card}>
        <Text style={ui.h2}>Unused photos (cleanup preview)</Text>
        <Text style={ui.body}>{d.orphans.note} Only photos older than {d.orphans.grace_days} days that no product, banner, layout or profile uses are listed. Checked {num(d.orphans.scanned)}.</Text>
        {d.orphans.items.length ? d.orphans.items.map((o: any) => <Text key={o.id} style={ui.mono}>{o.id} · {fmtBytes(o.stored_bytes)}</Text>)
          : <Text style={ui.body} testID="orphans-none">No unused photos found.</Text>}
      </View>
      <View style={ui.card}>
        <Text style={ui.h2}>Deletion history</Text>
        {d.deletion_history.length ? d.deletion_history.map((h: any, i: number) => (
          <Text key={i} style={ui.body}>{new Date(h.at * 1000).toLocaleString()} · {h.image_id} · {h.actor_email || "admin"} · {h.details?.reason}</Text>
        )) : <Text style={ui.body}>No photo files have been deleted by the library.</Text>}
      </View>
    </ScrollView>
  );
}
