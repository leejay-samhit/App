/**
 * Admin → SIM & Device Binding (Jun 2027).
 *
 * Independent switches for SIM Binding, Device Binding and chat enforcement,
 * plus the OTPly / SMS Gateway / "require both" switches that already live in
 * the SMS gateway settings (shown here, saved there — one source of truth).
 * Mobile numbers are masked; no secret or SIM fingerprint is ever returned.
 */
import React, { useCallback, useEffect, useState } from "react";
import {
  View, Text, StyleSheet, ScrollView, TouchableOpacity, ActivityIndicator, Switch,
  TextInput, RefreshControl,
} from "react-native";
import { SafeAreaView } from "react-native-safe-area-context";
import { Feather } from "@expo/vector-icons";
import { useRouter } from "expo-router";

import { api, formatApiError } from "../../src/api";
import { notify } from "../../src/notify";
import { colors, radii, spacing } from "../../src/theme";

type Cfg = {
  sim_binding_enabled: boolean; device_binding_enabled: boolean; enforce_comm: boolean;
  max_devices: number; sim_reverify_days: number; confirm_window_seconds: number; max_confirm_attempts: number;
  otply_enabled: boolean; sms_gateway_enabled: boolean; sms_gateway_available: boolean; require_both: boolean;
  counts: { active_devices: number; active_sim_bindings: number; rejected_24h: number };
  evidence_note: string;
};
type Dev = {
  device_id: string; user_id: string; name?: string; mobile: string; platform?: string; model?: string;
  last_seen_at?: string; sim_bound: boolean; sim_slot?: number | null; sim_carrier?: string | null;
};

const when = (iso?: string | null) =>
  iso ? new Date(iso).toLocaleString("en-IN", { dateStyle: "medium", timeStyle: "short" }) : "—";

export default function AdminBinding() {
  const router = useRouter();
  const [cfg, setCfg] = useState<Cfg | null>(null);
  const [devs, setDevs] = useState<Dev[]>([]);
  const [events, setEvents] = useState<any[]>([]);
  const [checks, setChecks] = useState<{ items: any[]; gateway_available: boolean; error?: string }>({ items: [], gateway_available: false });
  const [q, setQ] = useState("");
  const [nums, setNums] = useState<Record<string, string>>({});
  const [saving, setSaving] = useState(false);

  const load = useCallback(async () => {
    try {
      const [c, d, a] = await Promise.all([
        api.get<Cfg>("/admin/binding/config"),
        api.get<{ devices: Dev[] }>("/admin/binding/users", { params: { q } }),
        api.get<{ events: any[] }>("/admin/binding/audit", { params: { limit: 25 } }),
      ]);
      setCfg(c.data); setDevs(d.data.devices); setEvents(a.data.events);
      api.get("/admin/binding/verifications", { params: { limit: 30 } }).then((r) => setChecks(r.data)).catch((e) => setChecks({ items: [], gateway_available: false, error: formatApiError(e) }));
      setNums({
        max_devices: String(c.data.max_devices), sim_reverify_days: String(c.data.sim_reverify_days),
        confirm_window_seconds: String(c.data.confirm_window_seconds),
        max_confirm_attempts: String(c.data.max_confirm_attempts),
      });
    } catch (e) { notify("Could not load", formatApiError(e)); }
  }, [q]);

  useEffect(() => {
    const t = setTimeout(load, q ? 400 : 0);   // debounce the device search
    return () => clearTimeout(t);
  }, [load, q]);

  const patch = async (url: string, body: Record<string, any>) => {
    setSaving(true);
    try { await api.patch(url, body); } catch (e) { notify("Could not save", formatApiError(e)); }
    finally { setSaving(false); await load(); }
  };

  const revoke = (d: Dev) => notify("Revoke device?", `${d.name || "User"} · ${d.model || d.platform}. Their SIM check on this device ends too.`, [
    { text: "Cancel", style: "cancel" },
    { text: "Revoke", style: "destructive", onPress: async () => {
      try { await api.post(`/admin/binding/devices/${d.device_id}/revoke`, { reason: "revoked_by_admin" }); await load(); }
      catch (e) { notify("Failed", formatApiError(e)); }
    } },
  ]);

  const Toggle = ({ label, sub, value, onChange, testID }: any) => (
    <View style={styles.row}>
      <View style={{ flex: 1 }}>
        <Text style={styles.label}>{label}</Text>
        {sub ? <Text style={styles.sub}>{sub}</Text> : null}
      </View>
      <Switch value={!!value} onValueChange={onChange} disabled={saving} testID={testID}
        trackColor={{ true: colors.primary, false: colors.border }} />
    </View>
  );

  return (
    <SafeAreaView style={styles.safe} edges={["top"]}>
      <View style={styles.header}>
        <TouchableOpacity onPress={() => router.back()} style={styles.backBtn} testID="binding-back">
          <Feather name="arrow-left" size={20} color={colors.textMain} />
        </TouchableOpacity>
        <Text style={styles.headerTitle}>SIM & Device Binding</Text>
        <View style={styles.backBtn} />
      </View>
      {!cfg ? <ActivityIndicator style={{ marginTop: 32 }} color={colors.primary} /> : (
        <ScrollView contentContainerStyle={styles.body} keyboardShouldPersistTaps="handled"
          refreshControl={<RefreshControl refreshing={false} onRefresh={load} />}>
          <View style={styles.card}>
            <Text style={styles.cardTitle}>Controls</Text>
            <Toggle label="SIM Binding" sub="One tap: a code to the registered number is read automatically on this phone, which also confirms the chosen SIM is inside it"
              value={cfg.sim_binding_enabled} testID="tg-sim"
              onChange={(v: boolean) => patch("/admin/binding/config", { sim_binding_enabled: v })} />
            <Toggle label="Device Binding" sub="Each installation must be authorised on its own"
              value={cfg.device_binding_enabled} testID="tg-device"
              onChange={(v: boolean) => patch("/admin/binding/config", { device_binding_enabled: v })} />
            <Toggle label="Enforce on chat" sub="Off = checks run but chat is never blocked"
              value={cfg.enforce_comm} testID="tg-enforce"
              onChange={(v: boolean) => patch("/admin/binding/config", { enforce_comm: v })} />
            <Toggle label="OTPly WhatsApp OTP" value={cfg.otply_enabled} testID="tg-otply"
              onChange={(v: boolean) => patch("/admin/sms-gateway/config", { otply_enabled: v })} />
            <Toggle label="SMS Gateway" sub={cfg.sms_gateway_available ? "Ready" : "Not ready — see SMS gateway setup"}
              value={cfg.sms_gateway_enabled} testID="tg-sms"
              onChange={(v: boolean) => patch("/admin/sms-gateway/config", { enabled: v })} />
            <Toggle label="Require both methods" sub="WhatsApp code AND SMS proof before chat"
              value={cfg.require_both} testID="tg-both"
              onChange={(v: boolean) => patch("/admin/sms-gateway/config", { require_both: v })} />
            <Text style={styles.note}>{cfg.evidence_note}</Text>
          </View>

          <View style={styles.card}>
            <Text style={styles.cardTitle}>Limits</Text>
            {[
              ["max_devices", "Max authorised devices per account"],
              ["sim_reverify_days", "SIM re-check every (days)"],
              ["confirm_window_seconds", "Confirm window after SMS (seconds)"],
              ["max_confirm_attempts", "Max confirm attempts"],
            ].map(([k, label]) => (
              <View key={k} style={styles.row}>
                <Text style={[styles.label, { flex: 1 }]}>{label}</Text>
                <TextInput value={nums[k] || ""} onChangeText={(t) => setNums({ ...nums, [k]: t.replace(/\D/g, "") })}
                  keyboardType="number-pad" style={styles.input} testID={`lim-${k}`} />
              </View>
            ))}
            <TouchableOpacity style={styles.btn} disabled={saving} testID="lim-save"
              onPress={() => {
                if (Object.values(nums).some((v) => !v)) { notify("Check the limits", "Every limit needs a number."); return; }
                patch("/admin/binding/config", Object.fromEntries(Object.entries(nums).map(([k, v]) => [k, Number(v)])));
              }}>
              <Text style={styles.btnText}>Save limits</Text>
            </TouchableOpacity>
          </View>

          <View style={styles.card}>
            <Text style={styles.cardTitle}>
              Devices · {cfg.counts.active_devices} active · {cfg.counts.active_sim_bindings} SIM-bound · {cfg.counts.rejected_24h} rejected (24h)
            </Text>
            <TextInput value={q} onChangeText={setQ} placeholder="Search name, email or number"
              placeholderTextColor={colors.textMuted} style={styles.search} testID="binding-search" />
            {devs.length === 0 ? <Text style={styles.sub}>No authorised devices.</Text> : devs.map((d) => (
              <View key={d.device_id} style={styles.devRow}>
                <View style={{ flex: 1 }}>
                  <Text style={styles.label}>{d.name || "User"} · {d.mobile || "no number"}</Text>
                  <Text style={styles.sub}>
                    {d.model || d.platform} · seen {when(d.last_seen_at)} ·{" "}
                    {d.sim_bound ? `SIM ${(d.sim_slot ?? 0) + 1}${d.sim_carrier ? ` ${d.sim_carrier}` : ""} bound` : "SIM not bound"}
                  </Text>
                </View>
                <TouchableOpacity onPress={() => revoke(d)} style={styles.iconBtn} testID={`revoke-${d.device_id}`}>
                  <Feather name="x-circle" size={18} color={colors.error} />
                </TouchableOpacity>
              </View>
            ))}
          </View>

          <View style={styles.card} testID="binding-verifications">
            <Text style={styles.cardTitle}>
              Recent SIM checks{checks.error ? "" : ` · gateway ${checks.gateway_available ? "online" : "unavailable"}`}
            </Text>
            {checks.error ? <Text style={styles.sub}>Could not load SIM checks: {checks.error}</Text> : checks.items.length === 0 ? <Text style={styles.sub}>No SIM checks yet.</Text> : checks.items.map((v) => (
              <View key={v.id} style={styles.devRow}>
                <View style={{ flex: 1 }}>
                  <Text style={styles.label}>{v.mobile || "—"} · {v.status}{v.last_failure ? ` · ${v.last_failure}` : ""}</Text>
                  <Text style={styles.sub}>
                    #{v.id} · user {String(v.user_id).slice(0, 10)} · {v.method === "auto_code" ? "one-tap code" : "customer SMS"}
                    {v.send_status ? ` · SMS ${v.send_status}` : ""} · SIM {v.sim_slot == null ? "—" : v.sim_slot + 1}
                    {v.method === "auto_code" ? " (chosen by customer)" : ""} · {when(v.created_at)}
                    {v.sim_bound ? ` · bound, last verified ${when(v.last_verified_at)}` : " · not bound"}
                  </Text>
                </View>
              </View>
            ))}
          </View>

          <View style={styles.card}>
            <Text style={styles.cardTitle}>Recent security events</Text>
            {events.map((e) => (
              <Text key={e.id} style={styles.sub}>
                {when(e.at)} · {e.event}{e.reason ? ` · ${e.reason}` : ""}
              </Text>
            ))}
          </View>
        </ScrollView>
      )}
    </SafeAreaView>
  );
}

const styles = StyleSheet.create({
  safe: { flex: 1, backgroundColor: colors.background },
  header: { flexDirection: "row", alignItems: "center", justifyContent: "space-between",
    paddingHorizontal: spacing.md, paddingVertical: spacing.sm },
  backBtn: { width: 44, height: 44, alignItems: "center", justifyContent: "center" },
  headerTitle: { fontSize: 17, fontWeight: "800", color: colors.textMain },
  body: { padding: spacing.md, gap: 12, paddingBottom: 40 },
  card: { backgroundColor: colors.surface, borderRadius: radii.card, padding: 16, gap: 10,
    borderWidth: StyleSheet.hairlineWidth, borderColor: colors.border },
  cardTitle: { fontSize: 14, fontWeight: "800", color: colors.textMain },
  row: { flexDirection: "row", alignItems: "center", gap: 10, minHeight: 44 },
  label: { fontSize: 13.5, fontWeight: "700", color: colors.textMain },
  sub: { fontSize: 12, color: colors.textMuted, lineHeight: 17 },
  note: { fontSize: 11.5, color: colors.textMuted, fontStyle: "italic", lineHeight: 16 },
  input: { width: 80, minHeight: 40, borderRadius: radii.input, borderWidth: 1, borderColor: colors.border,
    paddingHorizontal: 10, color: colors.textMain, textAlign: "right" },
  search: { minHeight: 44, borderRadius: radii.input, borderWidth: 1, borderColor: colors.border,
    paddingHorizontal: 12, color: colors.textMain },
  btn: { minHeight: 44, borderRadius: radii.button, borderWidth: 1.5, borderColor: colors.primary,
    alignItems: "center", justifyContent: "center" },
  btnText: { fontSize: 13.5, fontWeight: "800", color: colors.primary },
  devRow: { flexDirection: "row", alignItems: "center", gap: 8, paddingVertical: 6,
    borderTopWidth: StyleSheet.hairlineWidth, borderTopColor: colors.border },
  iconBtn: { width: 44, height: 44, alignItems: "center", justifyContent: "center" },
});
