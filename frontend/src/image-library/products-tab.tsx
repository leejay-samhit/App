/** Image library → Products: each product with its photos and their review status. */
import React, { useCallback, useEffect, useState } from "react";
import { ActivityIndicator, FlatList, ScrollView, StyleSheet, Text, TextInput, TouchableOpacity, View } from "react-native";
import { Feather } from "@expo/vector-icons";
import { api, formatApiError } from "../api";
import { colors, spacing } from "../theme";
import { ProductImage } from "../product-image";
import { fmtBytes, StatusPill, ui } from "./ui";

type Photo = { ref: string; id?: string; cover: boolean; file_exists: boolean; status: string; stored_bytes?: number };
type Row = { product: { id: string; name?: string; category?: string }; photos: Photo[]; approved: number; has_issue: boolean };

export function ProductsTab({ onOpen, refreshKey }: { onOpen: (id: string) => void; refreshKey: number }) {
  const [q, setQ] = useState("");
  const [issues, setIssues] = useState(false);
  const [items, setItems] = useState<Row[]>([]);
  const [page, setPage] = useState(1);
  const [more, setMore] = useState(true);
  const [loading, setLoading] = useState(true);
  const [err, setErr] = useState("");

  const load = useCallback(async (p = 1) => {
    setLoading(true);
    try {
      const { data } = await api.get("/admin/image-library/products", { params: { q: q.trim() || undefined, page: p, limit: 20, only: issues ? "issues" : undefined } });
      setItems((prev) => (p === 1 ? data.items : [...prev, ...data.items]));
      setMore(data.items.length === 20); setPage(p); setErr("");
    } catch (e) { setErr(formatApiError(e)); } finally { setLoading(false); }
  }, [q, issues]);
  useEffect(() => { load(1); }, [issues, refreshKey]); // eslint-disable-line react-hooks/exhaustive-deps

  const card = ({ item }: { item: Row }) => (
    <View style={[ui.card, { marginBottom: 0 }]} testID={`prod-row-${item.product.id}`}>
      <View style={ui.row}>
        <Text style={[ui.strong, { flex: 1 }]} numberOfLines={1}>{item.product.name || item.product.id}</Text>
        {item.has_issue ? <Feather name="alert-triangle" size={16} color="#B26A00" /> : <Feather name="check-circle" size={16} color="#1E7D32" />}
      </View>
      <Text style={ui.body}>{item.product.category || "—"} · {item.approved} of {item.photos.length} photos approved</Text>
      <ScrollView horizontal showsHorizontalScrollIndicator={false} contentContainerStyle={{ gap: 8, paddingTop: 8 }}>
        {item.photos.map((ph) => (
          <TouchableOpacity key={ph.ref} disabled={!ph.id} onPress={() => ph.id && onOpen(ph.id)} style={st.photo} testID={`prod-photo-${ph.id || ph.ref}`}>
            <ProductImage uri={ph.file_exists ? ph.ref : undefined} name={item.product.name} style={st.thumb} resizeMode="cover" compact />
            {ph.cover ? <Text style={st.cover}>Cover</Text> : null}
            {ph.file_exists ? <StatusPill status={ph.status === "unregistered" ? "processing_failed" : ph.status} />
              : <Text style={[ui.pillText, { color: colors.error }]}>File missing</Text>}
            {ph.stored_bytes ? <Text style={ui.mono}>{fmtBytes(ph.stored_bytes)}</Text> : null}
          </TouchableOpacity>
        ))}
      </ScrollView>
    </View>
  );

  return (
    <View style={{ flex: 1 }}>
      <TextInput value={q} onChangeText={setQ} onSubmitEditing={() => load(1)} returnKeyType="search" placeholder="Product name, id or vendor id"
        placeholderTextColor={colors.textMuted} style={[ui.input, { marginBottom: 8 }]} testID="prod-search" />
      <View style={[ui.row, { marginBottom: 8 }]}>
        <TouchableOpacity onPress={() => setIssues(false)} style={[ui.chip, !issues && ui.chipOn]} testID="prod-filter-all"><Text style={[ui.chipText, !issues && ui.chipTextOn]}>All products</Text></TouchableOpacity>
        <TouchableOpacity onPress={() => setIssues(true)} style={[ui.chip, issues && ui.chipOn]} testID="prod-filter-issues"><Text style={[ui.chipText, issues && ui.chipTextOn]}>Needs attention</Text></TouchableOpacity>
      </View>
      {err ? <Text style={ui.body}>{err}</Text> : null}
      <FlatList data={items} keyExtractor={(x) => x.product.id} renderItem={card}
        contentContainerStyle={{ gap: spacing.sm, paddingBottom: 80 }}
        onEndReached={() => { if (!loading && more) load(page + 1); }} onEndReachedThreshold={0.5}
        ListEmptyComponent={loading ? <ActivityIndicator color={colors.primary} style={{ marginTop: 30 }} /> : (
          <View style={ui.empty} testID="prod-empty"><Feather name="package" size={32} color={colors.textMuted} /><Text style={ui.strong}>No products match</Text></View>
        )}
        ListFooterComponent={loading && items.length ? <ActivityIndicator color={colors.primary} /> : null} />
    </View>
  );
}

const st = StyleSheet.create({
  photo: { width: 96, gap: 4 },
  thumb: { width: 96, height: 96, borderRadius: 10 },
  cover: { fontSize: 10, fontWeight: "800", color: colors.primary },
});
