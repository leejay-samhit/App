/** Image library → Review / Library list (shared): filters, search, grid or list. */
import React, { useCallback, useEffect, useState } from "react";
import { ActivityIndicator, FlatList, ScrollView, StyleSheet, Text, TextInput, TouchableOpacity, useWindowDimensions, View } from "react-native";
import { Feather } from "@expo/vector-icons";
import { api, formatApiError } from "../api";
import { colors, spacing } from "../theme";
import { ProductImage } from "../product-image";
import { fmtBytes, LibImage, plural, STATUS, StatusPill, ui } from "./ui";

const FILTERS = [{ k: "", l: "All" }, ...Object.entries(STATUS).map(([k, v]) => ({ k, l: v.label }))];

export function ImageList({ fixedStatus, onOpen, refreshKey }: { fixedStatus?: string; onOpen: (id: string) => void; refreshKey: number }) {
  const [status, setStatus] = useState(fixedStatus || "");
  const [q, setQ] = useState("");
  const [items, setItems] = useState<LibImage[]>([]);
  const [total, setTotal] = useState(0);
  const [page, setPage] = useState(1);
  const [loading, setLoading] = useState(true);
  const [err, setErr] = useState("");
  const [grid, setGrid] = useState(true);

  const load = useCallback(async (p = 1) => {
    setLoading(true);
    try {
      const { data } = await api.get("/admin/image-library/items", { params: { status: status || undefined, q: q.trim() || undefined, page: p, limit: 30 } });
      setItems((prev) => (p === 1 ? data.items : [...prev, ...data.items])); setTotal(data.total); setPage(p); setErr("");
    } catch (e) { setErr(formatApiError(e)); } finally { setLoading(false); }
  }, [status, q]);
  useEffect(() => { load(1); }, [status, refreshKey]); // eslint-disable-line react-hooks/exhaustive-deps
  // Clearing the search box shows everything again without pressing Enter.
  useEffect(() => { if (!q.trim()) load(1); }, [q]); // eslint-disable-line react-hooks/exhaustive-deps
  const { width } = useWindowDimensions();
  const cols = grid ? Math.max(2, Math.min(6, Math.floor((width - 32) / 200))) : 1;

  const card = ({ item }: { item: LibImage }) => (
    <TouchableOpacity onPress={() => onOpen(item.id)} style={grid ? st.tile : st.rowItem} testID={`lib-item-${item.id}`}>
      <ProductImage uri={item.ref} name={item.product?.name} style={grid ? st.thumb : st.thumbSm} resizeMode="cover" compact />
      <View style={grid ? { padding: 8, gap: 3 } : { flex: 1, gap: 3 }}>
        <StatusPill status={item.status} />
        <Text style={ui.strong} numberOfLines={1}>{item.product?.name || "Not used by any product"}</Text>
        <Text style={ui.body} numberOfLines={1}>{item.product?.category || "—"} · {item.width}×{item.height} · {fmtBytes(item.stored_bytes)}</Text>
        <Text style={ui.body} numberOfLines={1}>{plural(item.references || 0, "product", "products")} · {plural(item.vendor_count || 0, "vendor", "vendors")}</Text>
        {!grid ? <Text style={ui.mono} numberOfLines={1}>{item.id} · {item.first_source_url || item.ref}</Text> : null}
      </View>
    </TouchableOpacity>
  );

  return (
    <View style={{ flex: 1 }}>
      <View style={[ui.row, { marginBottom: 8 }]}>
        <TextInput value={q} onChangeText={setQ} onSubmitEditing={() => load(1)} returnKeyType="search" placeholder="Product name, image id or photo link" placeholderTextColor={colors.textMuted} style={[ui.input, { flex: 1 }]} testID="lib-search" />
        <TouchableOpacity onPress={() => setGrid(!grid)} style={st.iconBtn} accessibilityLabel={grid ? "Show as list" : "Show as grid"} testID="lib-view-toggle">
          <Feather name={grid ? "list" : "grid"} size={18} color={colors.textMain} />
        </TouchableOpacity>
      </View>
      {!fixedStatus ? (
        <ScrollView horizontal showsHorizontalScrollIndicator={false} style={{ flexGrow: 0, flexShrink: 0, marginBottom: 8 }}>
          {FILTERS.map((f) => (
            <TouchableOpacity key={f.k || "all"} onPress={() => setStatus(f.k)} style={[ui.chip, status === f.k && ui.chipOn]} testID={`lib-filter-${f.k || "all"}`}>
              <Text style={[ui.chipText, status === f.k && ui.chipTextOn]}>{f.l}</Text>
            </TouchableOpacity>
          ))}
        </ScrollView>
      ) : null}
      {err ? <Text style={ui.body}>{err}</Text> : null}
      <Text style={[ui.body, { marginBottom: 6 }]}>{total.toLocaleString("en-IN")} {total === 1 ? "photo" : "photos"}</Text>
      <FlatList
        key={`${grid ? "g" : "l"}${cols}`}
        data={items}
        numColumns={cols}
        keyExtractor={(x) => x.id}
        renderItem={card}
        columnWrapperStyle={grid ? { gap: spacing.sm } : undefined}
        contentContainerStyle={{ gap: spacing.sm, paddingBottom: 80 }}
        onEndReached={() => { if (!loading && items.length < total) load(page + 1); }}
        onEndReachedThreshold={0.5}
        ListEmptyComponent={loading ? <ActivityIndicator color={colors.primary} style={{ marginTop: 30 }} /> : (
          <View style={ui.empty} testID="lib-empty">
            <Feather name={fixedStatus ? "check-circle" : "image"} size={32} color={colors.textMuted} />
            <Text style={ui.strong}>{fixedStatus ? "Nothing waiting for review" : "No photos match"}</Text>
            <Text style={ui.body}>{fixedStatus ? "Look-alike photos appear here when a vendor or import adds one." : "Try another filter or search."}</Text>
          </View>
        )}
        ListFooterComponent={loading && items.length ? <ActivityIndicator color={colors.primary} /> : null}
      />
    </View>
  );
}

const st = StyleSheet.create({
  tile: { flex: 1, backgroundColor: colors.surface, borderWidth: 1, borderColor: colors.border, borderRadius: 14, overflow: "hidden", maxWidth: 260 },
  thumb: { width: "100%", aspectRatio: 1 },
  rowItem: { flexDirection: "row", gap: 10, backgroundColor: colors.surface, borderWidth: 1, borderColor: colors.border, borderRadius: 14, padding: 8 },
  thumbSm: { width: 72, height: 72, borderRadius: 10 },
  iconBtn: { width: 44, height: 44, alignItems: "center", justifyContent: "center", borderWidth: 1, borderColor: colors.border, borderRadius: 12 },
});
