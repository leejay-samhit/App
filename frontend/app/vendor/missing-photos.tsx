/** Vendor → Missing photos: products whose photo is gone or that an admin asked
 *  to replace. One tap picks a photo and uploads it for that product only. */
import React, { useCallback, useState } from "react";
import { ActivityIndicator, FlatList, RefreshControl, StyleSheet, Text, TouchableOpacity, View } from "react-native";
import { SafeAreaView } from "react-native-safe-area-context";
import { Feather } from "@expo/vector-icons";
import { useFocusEffect, useRouter } from "expo-router";
import { api, formatApiError } from "../../src/api";
import { colors, spacing } from "../../src/theme";
import { popup } from "../../src/popup";
import { pickAndFitImage } from "../../src/image-fitter";

type Item = { product_id: string; name: string; missing: number; cover_missing: boolean; reason: string };

export default function MissingPhotos() {
  const router = useRouter();
  const [items, setItems] = useState<Item[] | null>(null);
  const [total, setTotal] = useState(0);
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState<string | null>(null);
  const [refreshing, setRefreshing] = useState(false);

  const load = useCallback(async () => {
    try { const { data } = await api.get("/vendor/me/missing-photos"); setItems(data.items); setTotal(data.count || 0); setErr(""); }
    catch (e) { setErr(formatApiError(e)); } finally { setRefreshing(false); }
  }, []);
  useFocusEffect(useCallback(() => { load(); }, [load]));

  const upload = async (it: Item) => {
    const img = await pickAndFitImage("product_image");
    if (!img) return;                 // picker cancelled or permission handled inside
    setBusy(it.product_id);
    try {
      await api.post(`/vendor/me/products/${it.product_id}/replace-photo`, { image: img });
      setItems((xs) => (xs || []).filter((x) => x.product_id !== it.product_id));
      setTotal((t) => Math.max(0, t - 1));
      popup.success(`“${it.name || "Product"}” now shows the new photo.`, "Photo updated");
    } catch (e) { popup.error(formatApiError(e), "Photo not uploaded", () => upload(it)); }
    finally { setBusy(null); }
  };

  return (
    <SafeAreaView style={st.safe} edges={["top"]}>
      <View style={st.header}>
        <TouchableOpacity onPress={() => router.back()} style={st.back} testID="missing-back" accessibilityLabel="Back">
          <Feather name="arrow-left" size={20} color={colors.textMain} />
        </TouchableOpacity>
        <Text style={st.title}>Missing photos</Text>
        {total ? <View style={st.pill}><Text style={st.pillText}>{total}</Text></View> : null}
      </View>
      {err ? (
        <View style={st.center} testID="missing-error">
          <Text style={st.emptyTitle}>Couldn&apos;t load your products</Text>
          <Text style={st.muted}>{err}</Text>
          <TouchableOpacity onPress={() => { setErr(""); setItems(null); load(); }} style={st.btn}><Text style={st.btnText}>Try again</Text></TouchableOpacity>
        </View>
      ) : !items ? (
        <ActivityIndicator color={colors.primary} style={{ marginTop: 40 }} />
      ) : (
        <FlatList
          data={items}
          keyExtractor={(i) => i.product_id}
          contentContainerStyle={{ padding: spacing.screen, flexGrow: 1 }}
          refreshControl={<RefreshControl refreshing={refreshing} onRefresh={() => { setRefreshing(true); load(); }} tintColor={colors.primary} />}
          ListHeaderComponent={items.length ? <Text style={[st.muted, { marginBottom: 10 }]}>Customers see a placeholder for these products until you upload a photo.{total > items.length ? ` Showing the newest ${items.length} of ${total}.` : ""}</Text> : null}
          ListEmptyComponent={
            <View style={st.center} testID="missing-empty">
              <View style={st.badge}><Feather name="check" size={26} color={colors.primary} /></View>
              <Text style={st.emptyTitle}>All your products have photos</Text>
              <Text style={st.muted}>We&apos;ll let you know if a photo ever goes missing.</Text>
            </View>
          }
          renderItem={({ item }) => (
            <View style={st.row} testID={`missing-${item.product_id}`}>
              <View style={st.icon}><Feather name="image" size={18} color={colors.textMuted} /></View>
              <View style={{ flex: 1 }}>
                <Text style={st.name} numberOfLines={2}>{item.name || "Unnamed product"}</Text>
                <Text style={st.muted}>{item.reason}{item.missing > 1 ? ` · ${item.missing} photos` : ""}</Text>
              </View>
              <TouchableOpacity disabled={busy === item.product_id} onPress={() => upload(item)} style={[st.btn, busy === item.product_id && { opacity: 0.6 }]} testID={`missing-upload-${item.product_id}`}>
                {busy === item.product_id ? <ActivityIndicator color={colors.primaryFg} size="small" /> : <Text style={st.btnText}>Upload</Text>}
              </TouchableOpacity>
            </View>
          )}
        />
      )}
    </SafeAreaView>
  );
}

const st = StyleSheet.create({
  safe: { flex: 1, backgroundColor: colors.background },
  header: { flexDirection: "row", alignItems: "center", gap: 10, paddingHorizontal: spacing.screen, paddingVertical: 8 },
  back: { width: 44, height: 44, borderRadius: 22, alignItems: "center", justifyContent: "center", backgroundColor: colors.surface, borderWidth: 1, borderColor: colors.border },
  title: { fontSize: 22, fontWeight: "800", color: colors.textMain },
  pill: { minWidth: 24, height: 24, borderRadius: 12, paddingHorizontal: 7, backgroundColor: colors.warning, alignItems: "center", justifyContent: "center" },
  pillText: { color: "#FFFFFF", fontWeight: "800", fontSize: 12 },
  row: { flexDirection: "row", alignItems: "center", gap: 12, padding: 12, borderRadius: 16, backgroundColor: colors.surface, borderWidth: 1, borderColor: colors.border, marginBottom: 10 },
  icon: { width: 44, height: 44, borderRadius: 12, backgroundColor: colors.surfaceMuted, alignItems: "center", justifyContent: "center" },
  name: { fontSize: 14, fontWeight: "700", color: colors.textMain },
  muted: { fontSize: 12, color: colors.textMuted, marginTop: 2, textAlign: "left" },
  btn: { minHeight: 44, minWidth: 88, paddingHorizontal: 16, borderRadius: 999, backgroundColor: colors.primary, alignItems: "center", justifyContent: "center" },
  btnText: { color: colors.primaryFg, fontWeight: "800" },
  center: { flex: 1, alignItems: "center", justifyContent: "center", padding: 32, gap: 6 },
  badge: { width: 60, height: 60, borderRadius: 30, backgroundColor: colors.brand100, alignItems: "center", justifyContent: "center", marginBottom: 6 },
  emptyTitle: { fontSize: 17, fontWeight: "800", color: colors.textMain, textAlign: "center" },
});
