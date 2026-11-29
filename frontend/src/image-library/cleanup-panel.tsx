/** Image library → Storage: select unused photos and remove them safely.
 *  Removed photos stay restorable for 7 days (file kept); then they are deleted
 *  automatically, unless something started using them again. */
import React, { useCallback, useEffect, useState } from "react";
import { ActivityIndicator, Text, TouchableOpacity, View, StyleSheet } from "react-native";
import { ProductImage } from "../product-image";
import { Feather } from "@expo/vector-icons";
import { api, formatApiError } from "../api";
import { colors } from "../theme";
import { popup, showPopup } from "../popup";
import { fmtBytes, num, ui } from "./ui";

export function CleanupPanel() {
  const [cands, setCands] = useState<any>(null);
  const [trash, setTrash] = useState<any[]>([]);
  const [sel, setSel] = useState<Set<string>>(new Set());
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);

  const load = useCallback(async () => {
    try {
      const [c, t] = await Promise.all([api.get("/admin/image-library/cleanup/candidates"), api.get("/admin/image-library/cleanup/trash")]);
      setCands(c.data); setTrash(t.data.items || []); setErr(""); setSel(new Set());
    } catch (e) { setErr(formatApiError(e)); }
  }, []);
  useEffect(() => { load(); }, [load]);

  const toggle = (id: string) => setSel((s) => { const n = new Set(s); if (n.has(id)) n.delete(id); else n.add(id); return n; });
  const items: any[] = cands?.items || [];
  const allOn = items.length > 0 && sel.size === items.length;
  const size = items.filter((i) => sel.has(i.id)).reduce((a, i) => a + (i.stored_bytes || 0), 0);

  const restore = async (ids: string[]) => {
    try {
      const { data } = await api.post("/admin/image-library/cleanup/restore", { image_ids: ids });
      popup.success(`${num(data.restored.length)} photo${data.restored.length === 1 ? "" : "s"} restored.`, "Photos restored");
      load();
    } catch (e) { popup.error(formatApiError(e), "Could not restore"); }
  };

  const remove = () => popup.confirm({
    title: `Remove ${num(sel.size)} unused photo${sel.size === 1 ? "" : "s"}?`,
    message: `They free about ${fmtBytes(size)}. Each one is checked again right now — any photo that is in use is skipped. You can restore them for ${cands?.undo_days || 7} days; after that they are deleted for good.`,
    confirmText: "Remove", destructive: true,
    onConfirm: async () => {
      setBusy(true);
      try {
        const ids = Array.from(sel);
        const { data } = await api.post("/admin/image-library/cleanup/trash", { image_ids: ids, confirm: true });
        const skipped = data.skipped?.length ? ` ${data.skipped.length} skipped (${data.skipped[0].reason}).` : "";
        await load();
        showPopup({
          kind: "success", title: "Photos removed",
          message: `${num(data.trashed.length)} photo${data.trashed.length === 1 ? "" : "s"} moved to Removed — restorable for ${data.undo_days} days.${skipped}`,
          buttons: data.trashed.length
            ? [{ text: "Undo", style: "cancel", onPress: () => restore(data.trashed) }, { text: "Got it" }]
            : [{ text: "Got it" }],
        });
      } catch (e) { popup.error(formatApiError(e), "Could not remove photos"); } finally { setBusy(false); }
    },
  });

  if (err) return <View style={ui.card}><Text style={[ui.body, { color: colors.error }]} testID="cleanup-error">{err}</Text></View>;
  if (!cands) return <View style={ui.card}><ActivityIndicator color={colors.primary} /></View>;
  return (
    <>
      <View style={ui.card} testID="cleanup-panel">
        <Text style={ui.h2}>Unused photos</Text>
        <Text style={ui.body}>
          Photos older than {cands.grace_days} days that no product, banner, layout or profile uses. Photos stored before the library existed are never listed. Checked {num(cands.scanned)}.
        </Text>
        {items.length ? (
          <>
            <TouchableOpacity onPress={() => setSel(allOn ? new Set() : new Set(items.map((i) => i.id)))} style={[ui.row, s.selAll]} testID="cleanup-select-all">
              <Feather name={allOn ? "check-square" : "square"} size={18} color={colors.primary} />
              <Text style={ui.strong}>{allOn ? "Clear selection" : `Select all (${num(items.length)})`}</Text>
            </TouchableOpacity>
            {items.map((i) => (
              <TouchableOpacity key={i.id} onPress={() => toggle(i.id)} style={s.item} testID={`cleanup-item-${i.id}`}>
                <Feather name={sel.has(i.id) ? "check-square" : "square"} size={18} color={sel.has(i.id) ? colors.primary : colors.textMuted} />
                <ProductImage uri={i.ref} style={s.thumb} resizeMode="cover" compact />
                <View style={{ flex: 1 }}>
                  <Text style={ui.mono} numberOfLines={1}>{i.id}</Text>
                  <Text style={ui.body}>{fmtBytes(i.stored_bytes)} · added {new Date(i.created_at * 1000).toLocaleDateString()}</Text>
                </View>
              </TouchableOpacity>
            ))}
            <TouchableOpacity disabled={!sel.size || busy} onPress={remove} style={[s.danger, (!sel.size || busy) && ui.dim]} testID="cleanup-remove">
              <Feather name="trash-2" size={15} color="#FFFFFF" />
              <Text style={s.dangerText}>{busy ? "Removing…" : sel.size ? `Remove ${num(sel.size)} · ${fmtBytes(size)}` : "Select photos to remove"}</Text>
            </TouchableOpacity>
          </>
        ) : <Text style={[ui.body, { marginTop: 8 }]} testID="cleanup-none">No unused photos found.</Text>}
      </View>
      <View style={ui.card} testID="cleanup-trash">
        <Text style={ui.h2}>Removed — restorable</Text>
        {trash.length ? trash.map((t) => (
          <View key={t.id} style={s.item}>
            <ProductImage uri={t.ref} style={s.thumb} resizeMode="cover" compact />
            <View style={{ flex: 1 }}>
              <Text style={ui.mono} numberOfLines={1}>{t.id}</Text>
              <Text style={ui.body}>Deleted for good on {new Date(t.purge_after * 1000).toLocaleDateString()}</Text>
            </View>
            <TouchableOpacity onPress={() => restore([t.id])} style={ui.btnGhost} testID={`cleanup-restore-${t.id}`}>
              <Text style={ui.btnGhostText}>Restore</Text>
            </TouchableOpacity>
          </View>
        )) : <Text style={ui.body}>Nothing removed in the last 7 days.</Text>}
      </View>
    </>
  );
}

const s = StyleSheet.create({
  selAll: { marginTop: 10, minHeight: 44 },
  item: { flexDirection: "row", alignItems: "center", gap: 10, minHeight: 56, paddingVertical: 6, borderBottomWidth: StyleSheet.hairlineWidth, borderBottomColor: colors.border },
  thumb: { width: 44, height: 44, borderRadius: 8, backgroundColor: colors.surfaceMuted },
  danger: { marginTop: 12, minHeight: 48, borderRadius: 14, backgroundColor: colors.error, flexDirection: "row", alignItems: "center", justifyContent: "center", gap: 8 },
  dangerText: { color: "#FFFFFF", fontWeight: "800" },
});
