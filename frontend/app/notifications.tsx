/**
 * Notification centre (Nov 2026 redesign). Filters, unread count, per-item
 * read/unread + hide, mark all read, skeletons, empty / error / offline states.
 * Opening a notification marks it read and goes to its screen (in-app routes only).
 */
import { useCallback, useMemo, useRef, useState } from "react";
import { View, Text, StyleSheet, FlatList, TouchableOpacity, RefreshControl, ScrollView } from "react-native";
import { SafeAreaView } from "react-native-safe-area-context";
import { Feather } from "@expo/vector-icons";
import { useFocusEffect, useRouter } from "expo-router";
import { api, formatApiError } from "../src/api";
import { colors, spacing } from "../src/theme";
import { popup } from "../src/popup";

type Notif = { id: string; kind: string; category?: string; title: string; body: string; read: boolean; created_at: string; action_url?: string };
type Filter = "all" | "unread" | "orders" | "payments" | "chat" | "updates";

const FILTERS: { k: Filter; l: string }[] = [
  { k: "all", l: "All" }, { k: "unread", l: "Unread" }, { k: "orders", l: "Orders" },
  { k: "payments", l: "Payments" }, { k: "chat", l: "Chat" }, { k: "updates", l: "Updates" },
];
const CAT_ICON: Record<string, any> = { orders: "package", payments: "credit-card", chat: "message-circle", updates: "bell" };
const KIND_ICON: Record<string, any> = { payout: "trending-up", withdrawal: "arrow-up-right", referral: "user-plus", welcome: "gift", service: "tool", security: "shield", ticket: "life-buoy" };
// Where a notification opens when it carries no explicit in-app link.
const KIND_ROUTE: Record<string, string> = { order: "/orders", chat: "/(tabs)/chat", ticket: "/tickets", wallet: "/(tabs)/wallet", payout: "/(tabs)/wallet", withdrawal: "/(tabs)/wallet", cashback: "/(tabs)/wallet" };

function ago(iso: string): string {
  const s = (Date.now() - new Date(iso).getTime()) / 1000;
  if (s < 60) return "Just now";
  if (s < 3600) return `${Math.floor(s / 60)} min ago`;
  if (s < 86400) return `${Math.floor(s / 3600)} h ago`;
  if (s < 7 * 86400) return `${Math.floor(s / 86400)} d ago`;
  return new Date(iso).toLocaleDateString();
}

export default function NotificationsScreen() {
  const router = useRouter();
  const [items, setItems] = useState<Notif[]>([]);
  const [filter, setFilter] = useState<Filter>("all");
  const [state, setState] = useState<"loading" | "ready" | "error" | "offline">("loading");
  const [err, setErr] = useState("");
  const [refreshing, setRefreshing] = useState(false);
  const loaded = useRef(false);
  const [unreadTotal, setUnreadTotal] = useState(0);
  const [more, setMore] = useState(true);
  const paging = useRef(false);

  const loadCount = useCallback(() => {
    api.get("/notifications/me/unread-count").then((r) => setUnreadTotal(r.data.total || 0)).catch(() => {});
  }, []);

  const params = useCallback((f: Filter) => (f === "all" ? {} : f === "unread" ? { unread_only: true } : { category: f }), []);

  const reqId = useRef(0);

  const load = useCallback(async () => {
    const mine = ++reqId.current;
    try {
      const { data } = await api.get<Notif[]>("/notifications/me", { params: { limit: 50, ...params(filter) } });
      if (mine !== reqId.current) return;        // a newer filter's answer wins
      setItems(data); setMore(data.length === 50); setState("ready"); loaded.current = true;
      loadCount();
    } catch (e: any) {
      const offline = !e?.response;
      setErr(formatApiError(e));
      // Keep what we already showed; only switch to the full error screen when there is nothing.
      setState(loaded.current ? (offline ? "offline" : "ready") : offline ? "offline" : "error");
    } finally { setRefreshing(false); }
  }, [filter, params, loadCount]);

  // Filters are answered by the server (category / unread), so they cover the whole history.
  useFocusEffect(useCallback(() => { load(); }, [load]));

  // Older pages: keyset cursor on created_at, never the whole history at once.
  const loadMore = useCallback(async () => {
    if (!more || paging.current || !items.length) return;
    paging.current = true;
    try {
      const { data } = await api.get<Notif[]>("/notifications/me", { params: { limit: 50, before: items[items.length - 1].created_at, ...params(filter) } });
      setItems((xs) => [...xs, ...data.filter((d) => !xs.some((x) => x.id === d.id))]);
      setMore(data.length === 50);
    } catch { /* keep what is shown; the next scroll retries */ } finally { paging.current = false; }
  }, [items, more, filter, params]);

  const unread = unreadTotal;
  // Already filtered by the server (rows read while on "Unread" are dropped in setRead).
  const shown = useMemo(() => items, [items]);

  const setRead = async (n: Notif, read: boolean) => {
    setItems((xs) => (filter === "unread" && read ? xs.filter((x) => x.id !== n.id) : xs.map((x) => (x.id === n.id ? { ...x, read } : x))));
    setUnreadTotal((u) => Math.max(0, u + (read ? -1 : 1)));
    try { await api.post(`/notifications/me/${n.id}/read`, { read }); }
    catch { setItems((xs) => xs.map((x) => (x.id === n.id ? { ...x, read: !read } : x))); loadCount(); }
  };
  const markAll = async () => {
    const before = items;
    setItems((xs) => xs.map((x) => ({ ...x, read: true })));
    setUnreadTotal(0);
    try { await api.post("/notifications/me/read-all"); }
    catch (e) { setItems(before); loadCount(); popup.error(formatApiError(e), "Could not mark as read"); }
  };
  const hide = (n: Notif) => popup.confirm({
    title: "Remove this notification?", message: "It will no longer appear in your list.", confirmText: "Remove", destructive: true,
    onConfirm: async () => {
      setItems((xs) => xs.filter((x) => x.id !== n.id));
      if (!n.read) setUnreadTotal((u) => Math.max(0, u - 1));
      try { await api.delete(`/notifications/me/${n.id}`); } catch (e) { popup.error(formatApiError(e), "Could not remove it"); load(); }
    },
  });
  const open = (n: Notif) => {
    if (!n.read) setRead(n, true);
    const target = typeof n.action_url === "string" && n.action_url.startsWith("/") && !n.action_url.startsWith("//") ? n.action_url : KIND_ROUTE[n.kind];
    if (target) router.push(target as any);
  };

  return (
    <SafeAreaView style={st.safe} edges={["top"]}>
      <View style={st.header}>
        <TouchableOpacity onPress={() => router.back()} style={st.backBtn} testID="notifs-back" accessibilityLabel="Back">
          <Feather name="arrow-left" size={20} color={colors.textMain} />
        </TouchableOpacity>
        <Text style={st.title}>Notifications</Text>
        {unread ? <View style={st.countPill} testID="notifs-unread-count"><Text style={st.countText}>{unread}</Text></View> : null}
        <View style={{ flex: 1 }} />
        {unread ? (
          <TouchableOpacity onPress={markAll} style={st.markAll} testID="notifs-mark-all"><Text style={st.markAllText}>Mark all as read</Text></TouchableOpacity>
        ) : null}
      </View>
      <View>
        <ScrollView horizontal showsHorizontalScrollIndicator={false} contentContainerStyle={st.chips}>
          {FILTERS.map((f) => (
            <TouchableOpacity key={f.k} onPress={() => { if (f.k !== filter) { setItems([]); setState("loading"); loaded.current = false; setFilter(f.k); } }} style={[st.chip, filter === f.k && st.chipOn]} testID={`notifs-filter-${f.k}`}>
              <Text style={[st.chipText, filter === f.k && st.chipTextOn]}>{f.l}</Text>
            </TouchableOpacity>
          ))}
        </ScrollView>
      </View>
      {state === "offline" ? (
        <View style={st.offline} testID="notifs-offline"><Feather name="wifi-off" size={14} color={colors.textMain} /><Text style={st.offlineText}>You&apos;re offline — showing your last loaded notifications.</Text></View>
      ) : null}

      {state === "loading" ? (
        <View style={{ padding: spacing.screen }} testID="notifs-loading">
          {[0, 1, 2, 3, 4].map((i) => (
            <View key={i} style={st.row}><View style={[st.icon, st.skel]} /><View style={{ flex: 1, gap: 8 }}><View style={[st.skel, { height: 12, width: "60%" }]} /><View style={[st.skel, { height: 10, width: "85%" }]} /></View></View>
          ))}
        </View>
      ) : state === "error" || (state === "offline" && !items.length) ? (
        <View style={st.empty} testID="notifs-error">
          <Feather name={state === "offline" ? "wifi-off" : "alert-circle"} size={32} color={colors.textMuted} />
          <Text style={st.emptyTitle}>{state === "offline" ? "You're offline" : "Couldn't load notifications"}</Text>
          <Text style={st.emptyText}>{err}</Text>
          <TouchableOpacity onPress={() => { setState("loading"); load(); }} style={st.retry} testID="notifs-retry"><Text style={st.retryText}>Try again</Text></TouchableOpacity>
        </View>
      ) : (
        <FlatList
          contentContainerStyle={{ paddingHorizontal: spacing.screen, paddingBottom: 40, flexGrow: 1 }}
          refreshControl={<RefreshControl refreshing={refreshing} onRefresh={() => { setRefreshing(true); load(); }} tintColor={colors.primary} />}
          data={shown}
          onEndReached={loadMore}
          onEndReachedThreshold={0.4}
          keyExtractor={(i) => i.id}
          ListEmptyComponent={
            <View style={st.empty} testID="notifs-empty">
              <View style={st.emptyBadge}><Feather name="check" size={26} color={colors.primary} /></View>
              <Text style={st.emptyTitle}>You&apos;re all caught up!</Text>
              <Text style={st.emptyText}>Your latest updates will appear here.</Text>
            </View>
          }
          renderItem={({ item }) => (
            <TouchableOpacity onPress={() => open(item)} onLongPress={() => hide(item)} style={st.row} testID={`notif-${item.id}`} accessibilityLabel={`${item.read ? "" : "Unread. "}${item.title}`}>
              <View style={st.icon}><Feather name={KIND_ICON[item.kind] || CAT_ICON[item.category || "updates"] || "bell"} size={17} color={item.read ? colors.textMuted : colors.primary} /></View>
              <View style={{ flex: 1 }}>
                <Text style={[st.itemTitle, item.read && st.readTitle]} numberOfLines={1}>{item.title}</Text>
                <Text style={st.itemBody} numberOfLines={2}>{item.body}</Text>
                <Text style={st.itemTime}>{ago(item.created_at)}</Text>
              </View>
              <View style={st.side}>
                {!item.read ? <View style={st.dot} testID={`notif-unread-${item.id}`} /> : null}
                <TouchableOpacity onPress={() => setRead(item, !item.read)} hitSlop={10} style={st.sideBtn} testID={`notif-toggle-${item.id}`}
                  accessibilityLabel={item.read ? "Mark as unread" : "Mark as read"}>
                  <Feather name={item.read ? "circle" : "check-circle"} size={16} color={colors.textMuted} />
                </TouchableOpacity>
                <TouchableOpacity onPress={() => hide(item)} hitSlop={10} style={st.sideBtn} testID={`notif-remove-${item.id}`} accessibilityLabel="Remove">
                  <Feather name="x" size={16} color={colors.textMuted} />
                </TouchableOpacity>
              </View>
            </TouchableOpacity>
          )}
        />
      )}
    </SafeAreaView>
  );
}

const st = StyleSheet.create({
  safe: { flex: 1, backgroundColor: colors.background },
  header: { flexDirection: "row", alignItems: "center", gap: 10, paddingHorizontal: spacing.screen, paddingTop: 8, paddingBottom: 6 },
  backBtn: { width: 44, height: 44, borderRadius: 22, alignItems: "center", justifyContent: "center", backgroundColor: colors.surface, borderWidth: 1, borderColor: colors.border },
  title: { fontSize: 22, fontWeight: "800", color: colors.textMain, letterSpacing: -0.4 },
  countPill: { minWidth: 24, height: 24, borderRadius: 12, paddingHorizontal: 7, backgroundColor: colors.primary, alignItems: "center", justifyContent: "center" },
  countText: { color: colors.primaryFg, fontSize: 12, fontWeight: "800" },
  markAll: { minHeight: 44, justifyContent: "center", paddingHorizontal: 4 },
  markAllText: { color: colors.primary, fontWeight: "800", fontSize: 13 },
  chips: { paddingHorizontal: spacing.screen, gap: 8, paddingVertical: 8 },
  chip: { minHeight: 36, paddingHorizontal: 14, borderRadius: 999, backgroundColor: colors.surfaceMuted, justifyContent: "center" },
  chipOn: { backgroundColor: colors.primary },
  chipText: { fontSize: 13, fontWeight: "700", color: colors.textMain },
  chipTextOn: { color: colors.primaryFg },
  offline: { flexDirection: "row", alignItems: "center", gap: 8, marginHorizontal: spacing.screen, marginBottom: 6, padding: 10, borderRadius: 12, backgroundColor: colors.brand100 },
  offlineText: { fontSize: 12, color: colors.textMain, flex: 1 },
  row: { flexDirection: "row", alignItems: "flex-start", gap: 12, paddingVertical: 14, borderBottomWidth: StyleSheet.hairlineWidth, borderBottomColor: colors.border },
  icon: { width: 40, height: 40, borderRadius: 20, backgroundColor: colors.surfaceMuted, alignItems: "center", justifyContent: "center" },
  skel: { backgroundColor: colors.surfaceMuted, borderRadius: 6 },
  itemTitle: { fontSize: 14, fontWeight: "700", color: colors.textMain },
  readTitle: { color: colors.textMuted, fontWeight: "600" },
  itemBody: { fontSize: 13, color: colors.textMuted, marginTop: 2, lineHeight: 18 },
  itemTime: { fontSize: 11, color: colors.textMuted, marginTop: 6 },
  side: { alignItems: "center", minWidth: 44 },
  dot: { width: 9, height: 9, borderRadius: 5, backgroundColor: colors.primary, marginTop: 4 },
  sideBtn: { width: 44, height: 44, alignItems: "center", justifyContent: "center" },
  empty: { flex: 1, alignItems: "center", justifyContent: "center", padding: 40, gap: 6 },
  emptyBadge: { width: 60, height: 60, borderRadius: 30, backgroundColor: colors.brand100, alignItems: "center", justifyContent: "center", marginBottom: 6 },
  emptyTitle: { fontSize: 17, fontWeight: "800", color: colors.textMain, textAlign: "center" },
  emptyText: { fontSize: 13, color: colors.textMuted, textAlign: "center" },
  retry: { marginTop: 12, minHeight: 44, paddingHorizontal: 20, borderRadius: 999, backgroundColor: colors.primary, justifyContent: "center" },
  retryText: { color: colors.primaryFg, fontWeight: "800" },
});
