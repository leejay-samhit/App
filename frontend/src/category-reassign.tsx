/**
 * Category reassignment (Feature 4, Dec 2026) — before an admin switches a
 * service category off, its active providers are moved to another ACTIVE
 * category. Only the category link changes; providers are never deleted.
 */
import React, { useEffect, useState } from "react";
import { ActivityIndicator, Modal, ScrollView, StyleSheet, Text, TouchableOpacity, View } from "react-native";
import { Feather } from "@expo/vector-icons";
import { api, formatApiError } from "./api";
import { notify } from "./notify";
import { colors } from "./theme";

type Cat = { id: string; name: string; active: boolean };

export function CategoryReassignSheet({ from, all, onClose, onDone }: {
  from: Cat | null; all: Cat[]; onClose: () => void; onDone: () => void;
}) {
  const [providers, setProviders] = useState<{ id: string; name?: string }[] | null>(null);
  const [to, setTo] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    setProviders(null); setTo(null);
    if (!from) return;
    api.get(`/admin/service-categories/${from.id}/providers`)
      .then((r) => setProviders(r.data?.providers || []))
      .catch((e) => { notify("Could not load providers", formatApiError(e)); setProviders([]); });
  }, [from]);

  const targets = all.filter((c) => c.active && from && c.id !== from.id);
  const move = async () => {
    if (!from || !to) return;
    setBusy(true);
    try {
      const r = await api.post(`/admin/service-categories/${from.id}/reassign`, { to_category_id: to, deactivate_old: true });
      notify("Providers moved", `${r.data.moved} provider(s) moved${r.data.deactivated ? ` and "${from.name}" switched off` : ""}.`);
      onDone();
    } catch (e) {
      notify("Could not move providers", formatApiError(e));
    } finally { setBusy(false); }
  };

  return (
    <Modal visible={!!from} transparent animationType="slide" onRequestClose={onClose}>
      <View style={st.backdrop}>
        <View style={st.sheet} testID="cat-reassign-sheet">
          <Text style={st.title}>Move providers first</Text>
          <Text style={st.sub}>
            &quot;{from?.name}&quot; still has active providers. Choose where they go — their profiles, ratings and history stay the same. The old category is then switched off (kept, not deleted).
          </Text>
          {providers === null ? <ActivityIndicator color={colors.primary} style={{ marginVertical: 16 }} /> : (
            <ScrollView style={{ maxHeight: 360 }}>
              <Text style={st.label}>{providers.length} PROVIDER{providers.length === 1 ? "" : "S"}</Text>
              {providers.slice(0, 20).map((p) => (
                <Text key={p.id} style={st.provider} numberOfLines={1}>• {p.name || p.id}</Text>
              ))}
              {providers.length > 20 ? <Text style={st.sub}>…and {providers.length - 20} more</Text> : null}
              <Text style={[st.label, { marginTop: 12 }]}>MOVE TO</Text>
              {targets.map((c) => (
                <TouchableOpacity key={c.id} onPress={() => setTo(c.id)} style={[st.opt, to === c.id && st.optOn]} testID={`cat-reassign-to-${c.id}`}>
                  <Feather name={to === c.id ? "check-circle" : "circle"} size={16} color={to === c.id ? colors.primary : colors.textMuted} />
                  <Text style={st.optText}>{c.name}</Text>
                </TouchableOpacity>
              ))}
              {targets.length === 0 ? <Text style={st.sub}>No other active category — create or switch one on first.</Text> : null}
            </ScrollView>
          )}
          <View style={{ flexDirection: "row", gap: 10, marginTop: 14 }}>
            <TouchableOpacity onPress={onClose} style={[st.btn, st.btnGhost]} testID="cat-reassign-cancel">
              <Text style={[st.btnText, { color: colors.textMain }]}>Cancel</Text>
            </TouchableOpacity>
            <TouchableOpacity onPress={move} disabled={!to || busy} style={[st.btn, (!to || busy) && { opacity: 0.5 }]} testID="cat-reassign-go">
              {busy ? <ActivityIndicator color={colors.primaryFg} /> : <Text style={st.btnText}>Move & switch off</Text>}
            </TouchableOpacity>
          </View>
        </View>
      </View>
    </Modal>
  );
}

const st = StyleSheet.create({
  backdrop: { flex: 1, backgroundColor: "rgba(0,0,0,0.4)", justifyContent: "flex-end" },
  sheet: { backgroundColor: colors.surface, borderTopLeftRadius: 24, borderTopRightRadius: 24, padding: 20, paddingBottom: 32 },
  title: { fontSize: 18, fontWeight: "800", color: colors.textMain },
  sub: { fontSize: 13, color: colors.textMuted, marginTop: 6, lineHeight: 18 },
  label: { fontSize: 11, fontWeight: "800", letterSpacing: 1, color: colors.textMuted, marginTop: 14, marginBottom: 6 },
  provider: { fontSize: 13.5, color: colors.textMain, paddingVertical: 2 },
  opt: { flexDirection: "row", alignItems: "center", gap: 10, minHeight: 44, paddingHorizontal: 12, borderRadius: 12,
    borderWidth: 1, borderColor: colors.border, marginBottom: 6 },
  optOn: { borderColor: colors.primary, backgroundColor: colors.brand100 },
  optText: { fontSize: 14, fontWeight: "600", color: colors.textMain },
  btn: { flex: 1, minHeight: 48, borderRadius: 14, alignItems: "center", justifyContent: "center", backgroundColor: colors.primary },
  btnGhost: { backgroundColor: colors.surfaceMuted },
  btnText: { fontSize: 14.5, fontWeight: "800", color: colors.primaryFg },
});
