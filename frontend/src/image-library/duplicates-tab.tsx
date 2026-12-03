/** Image library → Duplicates: suggested merges; admin picks which photo stays. Undo for 7 days. */
import React, { useCallback, useEffect, useState } from "react";
import { ActivityIndicator, Alert, Platform, ScrollView, StyleSheet, Text, TouchableOpacity, View } from "react-native";
import { Feather } from "@expo/vector-icons";
import { api, formatApiError } from "../api";
import { colors } from "../theme";
import { ProductImage } from "../product-image";
import { fmtBytes, plural, StatusPill, ui } from "./ui";

type Img = { id: string; ref: string; status: string; width: number; height: number; stored_bytes: number; references: number; products: { name?: string }[] };
type Group = { kind: "exact" | "same_photo"; similarity?: number; images: Img[] };

const confirmAsk = (msg: string) => new Promise<boolean>((res) => {
  if (Platform.OS === "web") { res(window.confirm(msg)); return; }
  Alert.alert("Merge photos?", msg, [{ text: "Cancel", style: "cancel", onPress: () => res(false) }, { text: "Merge", onPress: () => res(true) }]);
});

export function DuplicatesTab({ onChanged }: { onChanged: () => void }) {
  const [items, setItems] = useState<Group[] | null>(null);
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState("");
  const [last, setLast] = useState<{ id: string; n: number } | null>(null);

  const load = useCallback(async () => {
    try { const { data } = await api.get("/admin/image-library/duplicates"); setItems(data.items); setErr(""); }
    catch (e) { setErr(formatApiError(e)); }
  }, []);
  useEffect(() => { load(); }, [load]);

  const merge = async (keep: Img, drop: Img) => {
    if (!(await confirmAsk(`Keep the ${keep.width}×${keep.height} photo. ${plural(drop.references, "product", "products")} using the other one will show it instead. The other photo is kept for 7 days so you can undo.`))) return;
    setBusy(drop.id);
    try {
      const { data } = await api.post("/admin/image-library/duplicates/merge", { keep_id: keep.id, drop_id: drop.id, confirm: true });
      setLast({ id: data.merge_id, n: data.products_updated }); onChanged(); await load();
    } catch (e) { setErr(formatApiError(e)); } finally { setBusy(""); }
  };
  const undo = async () => {
    if (!last) return;
    setBusy("undo");
    try { await api.post(`/admin/image-library/duplicates/merge/${last.id}/undo`); setLast(null); onChanged(); await load(); }
    catch (e) { setErr(formatApiError(e)); } finally { setBusy(""); }
  };

  if (!items && !err) return <ActivityIndicator color={colors.primary} style={{ marginTop: 40 }} />;
  return (
    <ScrollView contentContainerStyle={{ paddingBottom: 80 }}>
      <Text style={[ui.body, { marginBottom: 8 }]}>
        Suggestions only. Nothing changes until you choose which photo stays. A look-alike never proves two products are the same, so check the product names.
      </Text>
      {err ? <Text style={[ui.body, { color: colors.error }]}>{err}</Text> : null}
      {last ? (
        <View style={[ui.card, ui.row]} testID="dup-undo-bar">
          <Text style={[ui.body, { flex: 1 }]}>Merged · {plural(last.n, "product", "products")} updated</Text>
          <TouchableOpacity onPress={undo} style={ui.btnGhost} disabled={busy === "undo"} testID="dup-undo"><Text style={ui.btnGhostText}>Undo</Text></TouchableOpacity>
        </View>
      ) : null}
      {items && !items.length ? (
        <View style={ui.empty} testID="dup-empty"><Feather name="check-circle" size={32} color={colors.textMuted} /><Text style={ui.strong}>No duplicates found</Text></View>
      ) : null}
      {(items || []).map((g, gi) => (
        <View key={gi} style={ui.card} testID={`dup-group-${gi}`}>
          <Text style={ui.h2}>{g.kind === "exact" ? "Exactly the same file" : `Same photo, other size${g.similarity ? ` · ${g.similarity}% alike` : ""}`}</Text>
          {g.images.map((im) => {
            const other = g.images.find((x) => x.id !== im.id)!;
            return (
              <View key={im.id} style={[ui.row, st.item]}>
                <ProductImage uri={im.ref} style={st.thumb} resizeMode="cover" compact />
                <View style={{ flex: 1, gap: 2 }}>
                  <StatusPill status={im.status} />
                  <Text style={ui.strong} numberOfLines={1}>{im.products[0]?.name || "Not used by any product"}</Text>
                  <Text style={ui.body}>{im.width}×{im.height} · {fmtBytes(im.stored_bytes)} · {plural(im.references, "product", "products")}</Text>
                </View>
                {im.status === "approved" ? (
                  <TouchableOpacity onPress={() => merge(im, other)} disabled={!!busy} style={ui.btnGhost} testID={`dup-keep-${im.id}`}>
                    {busy === other.id ? <ActivityIndicator color={colors.primary} /> : <Text style={ui.btnGhostText}>Keep this</Text>}
                  </TouchableOpacity>
                ) : null}
              </View>
            );
          })}
        </View>
      ))}
    </ScrollView>
  );
}

const st = StyleSheet.create({
  item: { paddingVertical: 6 },
  thumb: { width: 64, height: 64, borderRadius: 10 },
});
