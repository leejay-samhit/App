/**
 * Admin sign-ins — every admin/staff sign-in with device, platform, time and IP.
 * Super admins also get an in-app + push alert for each one (core/login_history.py).
 */
import { useCallback, useState } from "react";
import { ActivityIndicator, RefreshControl, ScrollView, StyleSheet, Text, TouchableOpacity, View } from "react-native";
import { SafeAreaView } from "react-native-safe-area-context";
import { Feather } from "@expo/vector-icons";
import { useFocusEffect, useRouter } from "expo-router";
import { api, formatApiError } from "../../src/api";
import { colors, radii, spacing } from "../../src/theme";

type Row = {
  id: string; name?: string; email?: string; admin_role: string; device_label: string; platform: string;
  ip?: string; method: string; is_new_device: boolean; is_active: boolean; created_at: string;
};

const when = (iso: string) => new Date(iso).toLocaleString(undefined, {
  day: "numeric", month: "short", hour: "numeric", minute: "2-digit",
});

export default function AdminLoginsScreen() {
  const router = useRouter();
  const [items, setItems] = useState<Row[]>([]);
  const [err, setErr] = useState("");
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);

  const load = useCallback(async () => {
    try {
      const { data } = await api.get<{ items: Row[] }>("/admin/admin-logins");
      setItems(data?.items || []); setErr("");
    } catch (e) {
      setErr(formatApiError(e));
    } finally { setLoading(false); setRefreshing(false); }
  }, []);

  useFocusEffect(useCallback(() => { load(); }, [load]));

  return (
    <SafeAreaView style={styles.safe} edges={["top"]}>
      <View style={styles.header}>
        <TouchableOpacity onPress={() => router.back()} style={styles.iconBtn} testID="admin-logins-back">
          <Feather name="arrow-left" size={20} color={colors.textMain} />
        </TouchableOpacity>
        <Text style={styles.title}>Admin sign-ins</Text>
        <View style={{ width: 44 }} />
      </View>
      {loading ? (
        <View style={styles.center}><ActivityIndicator color={colors.primary} /></View>
      ) : (
        <ScrollView contentContainerStyle={{ padding: spacing.screen, paddingBottom: 40 }}
          refreshControl={<RefreshControl refreshing={refreshing} onRefresh={() => { setRefreshing(true); load(); }} />}>
          <Text style={styles.note}>Super admins get an alert every time an admin or staff member signs in.</Text>
          {err ? <Text style={styles.err} testID="admin-logins-error">{err}</Text> : null}
          {!err && items.length === 0 ? <Text style={styles.note}>No admin sign-ins yet.</Text> : null}
          {items.map((r) => (
            <View key={r.id} style={styles.card} testID={`admin-login-${r.id}`}>
              <View style={{ flex: 1 }}>
                <Text style={styles.name}>{r.name || r.email || "Admin"} · {r.admin_role.replace("_", " ")}</Text>
                <Text style={styles.sub}>{r.device_label} · {r.platform} · {when(r.created_at)}</Text>
                <Text style={styles.sub}>{r.method.replace("_", " ")}{r.ip ? ` · IP ${r.ip}` : ""}</Text>
              </View>
              <View style={{ alignItems: "flex-end", gap: 4 }}>
                {r.is_new_device ? <Text style={[styles.tag, { color: colors.warning }]}>New device</Text> : null}
                {r.is_active ? <Text style={[styles.tag, { color: colors.success }]}>Signed in</Text> : null}
              </View>
            </View>
          ))}
        </ScrollView>
      )}
    </SafeAreaView>
  );
}

const styles = StyleSheet.create({
  safe: { flex: 1, backgroundColor: colors.background },
  header: { flexDirection: "row", alignItems: "center", justifyContent: "space-between", paddingHorizontal: 8, paddingVertical: 8 },
  iconBtn: { width: 44, height: 44, alignItems: "center", justifyContent: "center" },
  title: { fontSize: 18, fontWeight: "700", color: colors.textMain },
  center: { flex: 1, alignItems: "center", justifyContent: "center" },
  note: { color: colors.textMuted, fontSize: 13, marginBottom: 12 },
  err: { color: colors.error, fontSize: 13, marginBottom: 12 },
  card: { flexDirection: "row", gap: 12, padding: 14, borderRadius: radii.card, backgroundColor: colors.surface,
    borderWidth: 1, borderColor: colors.border, marginBottom: 8 },
  name: { fontSize: 15, fontWeight: "600", color: colors.textMain, textTransform: "capitalize" },
  sub: { fontSize: 12, color: colors.textMuted, marginTop: 2 },
  tag: { fontSize: 12, fontWeight: "700" },
});
