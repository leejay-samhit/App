/**
 * Admin → SMS Gateway (Jun-2027).
 *
 * Configures the Android phone that acts as Slangcart's SMS gateway
 * (https://sms-gateway-api-simpapp.web.app/documentation) and shows, honestly,
 * whether the thing is actually usable right now.
 *
 * Two independent directions live here:
 *   • Incoming  — customers prove a number by texting "SC LOGIN <code>" to the
 *                 gateway SIM. This is what mobile verification uses.
 *   • Outgoing  — the server can send an SMS through the same phone. The test
 *                 button exercises ONLY this path and says so.
 *
 * The gateway API key is never shown or returned: the panel reports whether
 * the server holds one, nothing more.
 */
import React, { useCallback, useEffect, useState } from "react";
import {
  View,
  Text,
  StyleSheet,
  ScrollView,
  TextInput,
  TouchableOpacity,
  ActivityIndicator,
  Switch,
  Platform,
  RefreshControl,
} from "react-native";
import * as Clipboard from "expo-clipboard";
import { SafeAreaView } from "react-native-safe-area-context";
import { Feather } from "@expo/vector-icons";
import { useRouter } from "expo-router";

import { api, formatApiError } from "../../src/api";
import { colors, radii, spacing } from "../../src/theme";
import { notify } from "../../src/notify";

type Config = {
  enabled: boolean;
  sim_number: string;
  policy: "fallback" | "always";
  auto_reply: boolean;
  api_key_set: boolean;
  incoming_key_set: boolean;
  incoming_webhook_url: string;
  status_webhook_url: string;
  available: boolean;
  last_incoming_at?: string | null;
  last_verified_at?: string | null;
  last_send_code?: string | null;
  last_send_at?: string | null;
  failed_webhooks: number;
  failed_matches: number;
  verified_total: number;
  pending_total: number;
  whatsapp_otp_available: boolean;
  otply_enabled: boolean;
  require_both: boolean;
};

const when = (iso?: string | null) =>
  iso ? new Date(iso).toLocaleString("en-IN", { dateStyle: "medium", timeStyle: "short" }) : "never";

export default function AdminSmsGateway() {
  const router = useRouter();
  const [cfg, setCfg] = useState<Config | null>(null);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [sim, setSim] = useState("");
  const [testTo, setTestTo] = useState("");
  const [testing, setTesting] = useState(false);
  const [result, setResult] = useState("");

  const load = useCallback(async () => {
    try {
      const { data } = await api.get<Config>("/admin/sms-gateway/config");
      setCfg(data);
      setSim(data.sim_number?.replace("+91", "") || "");
    } catch (e) {
      notify("Could not load", formatApiError(e));
    } finally { setLoading(false); }
  }, []);

  useEffect(() => { load(); }, [load]);

  const patch = async (body: Record<string, any>) => {
    setSaving(true);
    try {
      await api.patch("/admin/sms-gateway/config", body);
      await load();
    } catch (e) {
      notify("Could not save", formatApiError(e));
      await load();
    } finally { setSaving(false); }
  };

  const copy = async (value: string, label: string) => {
    await Clipboard.setStringAsync(value);
    setResult(`${label} copied.`);
  };

  const testSend = async () => {
    const digits = testTo.replace(/\D/g, "").slice(-10);
    if (digits.length !== 10) { notify("Check the number", "Enter a 10-digit mobile number."); return; }
    setTesting(true); setResult("");
    try {
      const { data } = await api.post<any>("/admin/sms-gateway/test-send", {
        mobile: digits,
        message: "Slangcart gateway test. No action needed.",
      });
      setResult(`Queued to the gateway phone (id ${data.sms_id}). Queued is not delivery, and this does not verify anyone.`);
      await load();
    } catch (e) {
      setResult(`Failed: ${formatApiError(e)}`);
      await load();
    } finally { setTesting(false); }
  };

  const checklist = cfg ? [
    { ok: cfg.api_key_set, text: "Gateway API key stored on the server" },
    { ok: cfg.incoming_key_set, text: "Incoming-forwarding secret stored on the server" },
    { ok: !!cfg.sim_number, text: "Gateway SIM number saved below" },
    { ok: cfg.enabled, text: "Gateway switched on" },
    { ok: !!cfg.last_incoming_at, text: "At least one SMS forwarded from the phone" },
    { ok: !!cfg.last_verified_at, text: "At least one customer verified by SMS" },
  ] : [];

  return (
    <SafeAreaView style={styles.safe} edges={["top"]}>
      <View style={styles.header}>
        <TouchableOpacity onPress={() => router.back()} style={styles.backBtn} testID="sms-gw-back">
          <Feather name="arrow-left" size={20} color={colors.textMain} />
        </TouchableOpacity>
        <Text style={styles.headerTitle}>SMS Gateway</Text>
        <View style={styles.backBtn} />
      </View>

      {loading ? (
        <ActivityIndicator style={{ marginTop: 32 }} color={colors.primary} />
      ) : !cfg ? null : (
        <ScrollView
          contentContainerStyle={styles.body}
          refreshControl={<RefreshControl refreshing={false} onRefresh={load} />}
          keyboardShouldPersistTaps="handled"
        >
          {/* Live status */}
          <View style={[styles.card, { borderColor: cfg.available ? colors.success : colors.border }]}>
            <View style={styles.rowBetween}>
              <View style={{ flex: 1 }}>
                <Text style={styles.cardTitle}>
                  {cfg.available ? "Ready for customer verification" : "Not available to customers"}
                </Text>
                <Text style={styles.cardBody}>
                  {cfg.available
                    ? "Customers can prove a number by sending one SMS to the gateway SIM."
                    : "Finish the checklist below. Until then only the WhatsApp code is offered."}
                </Text>
              </View>
              <Switch
                value={cfg.enabled}
                onValueChange={(v) => patch({ enabled: v })}
                disabled={saving}
                testID="sms-gw-enabled"
              />
            </View>
            <View style={styles.statGrid}>
              <Stat label="Verified" value={String(cfg.verified_total)} />
              <Stat label="Waiting" value={String(cfg.pending_total)} />
              <Stat label="Rejected SMS" value={String(cfg.failed_matches || 0)} />
              <Stat label="Bad webhooks" value={String(cfg.failed_webhooks || 0)} />
            </View>
            <Text style={styles.meta}>Last SMS forwarded: {when(cfg.last_incoming_at)}</Text>
            <Text style={styles.meta}>Last customer verified: {when(cfg.last_verified_at)}</Text>
            <Text style={styles.meta}>
              Last outgoing attempt: {cfg.last_send_code || "none"} · {when(cfg.last_send_at)}
            </Text>
            <Text style={styles.meta}>
              WhatsApp code (OTPly): {cfg.whatsapp_otp_available ? "available" : "not configured"}
            </Text>
          </View>

          {/* Checklist */}
          <Text style={styles.sectionLabel}>SETUP CHECKLIST</Text>
          <View style={styles.card}>
            {checklist.map((c) => (
              <View key={c.text} style={styles.checkRow}>
                <Feather
                  name={c.ok ? "check-circle" : "circle"}
                  size={15}
                  color={c.ok ? colors.success : colors.textMuted}
                />
                <Text style={[styles.checkText, !c.ok && { color: colors.textMuted }]}>{c.text}</Text>
              </View>
            ))}
            <Text style={styles.cardBody}>
              On the gateway phone: install the SMS Gateway app, sign in, keep a working SIM and
              internet, and leave the app running. The phone is not always online — if it sleeps,
              SMS stops arriving and customers fall back to the WhatsApp code.
            </Text>
          </View>

          {/* Gateway SIM */}
          <Text style={styles.sectionLabel}>GATEWAY SIM NUMBER</Text>
          <View style={styles.card}>
            <Text style={styles.cardBody}>
              The number customers text. This is the gateway phone&apos;s own number.
            </Text>
            <View style={styles.inputRow}>
              <Text style={styles.prefix}>+91</Text>
              <TextInput
                value={sim}
                onChangeText={(v) => setSim(v.replace(/\D/g, "").slice(0, 10))}
                placeholder="10-digit number"
                placeholderTextColor={colors.textMuted}
                keyboardType="number-pad"
                maxLength={10}
                style={styles.input}
                testID="sms-gw-sim"
              />
            </View>
            <TouchableOpacity
              onPress={() => patch({ sim_number: sim })}
              disabled={saving}
              style={[styles.primaryBtn, saving && { opacity: 0.6 }]}
              testID="sms-gw-save-sim"
            >
              <Text style={styles.primaryBtnText}>Save number</Text>
            </TouchableOpacity>
          </View>

          {/* Webhooks to paste into the Android app */}
          <Text style={styles.sectionLabel}>PASTE THESE INTO THE ANDROID APP</Text>
          <View style={styles.card}>
            <Text style={styles.fieldLabel}>Incoming SMS Forwarding → URL</Text>
            <Text style={styles.mono} selectable testID="sms-gw-incoming-url">{cfg.incoming_webhook_url}</Text>
            <TouchableOpacity onPress={() => copy(cfg.incoming_webhook_url, "Incoming URL")} style={styles.linkBtn}>
              <Feather name="copy" size={13} color={colors.primary} />
              <Text style={styles.linkText}>Copy incoming URL</Text>
            </TouchableOpacity>

            <Text style={styles.fieldLabel}>API Gateway → Webhook URL (delivery status)</Text>
            <Text style={styles.mono} selectable>{cfg.status_webhook_url}</Text>
            <TouchableOpacity onPress={() => copy(cfg.status_webhook_url, "Status URL")} style={styles.linkBtn}>
              <Feather name="copy" size={13} color={colors.primary} />
              <Text style={styles.linkText}>Copy status URL</Text>
            </TouchableOpacity>

            <Text style={styles.cardBody}>
              Incoming SMS Forwarding also needs the API key you saved on the server — type the
              same secret there. The server never shows a saved key back to anyone.
            </Text>
          </View>

          {/* Provider switches — Jun-2027 (Priority 5) */}
          <Text style={styles.sectionLabel}>VERIFICATION PROVIDERS</Text>
          <View style={styles.card}>
            <View style={styles.rowBetween}>
              <View style={{ flex: 1 }}>
                <Text style={styles.optionTitle}>WhatsApp codes (OTPly)</Text>
                <Text style={styles.optionSub}>
                  {cfg.whatsapp_otp_available
                    ? "Provider key is on the server."
                    : "No provider key on the server — switching this on will not send anything."}
                </Text>
              </View>
              <Switch
                value={cfg.otply_enabled}
                onValueChange={(v) => patch({ otply_enabled: v })}
                disabled={saving}
                testID="sms-gw-otply-enabled"
              />
            </View>
            {!cfg.otply_enabled && !cfg.available ? (
              <Text style={styles.cardBody}>
                Both methods are off, so mobile verification is locked. Customers can still shop,
                browse and order — they are told to try verifying later.
              </Text>
            ) : null}
            <View style={styles.rowBetween}>
              <View style={{ flex: 1 }}>
                <Text style={styles.optionTitle}>Require both methods</Text>
                <Text style={styles.optionSub}>
                  A WhatsApp code alone would not be enough — the customer must also prove the SIM
                  by SMS. Turn on only once the gateway phone is live and tested.
                </Text>
              </View>
              <Switch
                value={cfg.require_both}
                onValueChange={(v) => patch({ require_both: v })}
                disabled={saving || !cfg.available}
                testID="sms-gw-require-both"
              />
            </View>
          </View>

          {/* Policy */}
          <Text style={styles.sectionLabel}>WHEN TO OFFER SMS</Text>
          <View style={styles.card}>
            {([
              ["fallback", "Only when the WhatsApp code can't be used", "Recommended. WhatsApp stays primary."],
              ["always", "Next to the WhatsApp code, always", "Customers pick whichever they prefer."],
            ] as const).map(([value, title, sub]) => (
              <TouchableOpacity
                key={value}
                onPress={() => patch({ policy: value })}
                style={styles.optionRow}
                testID={`sms-gw-policy-${value}`}
              >
                <Feather
                  name={cfg.policy === value ? "check-circle" : "circle"}
                  size={17}
                  color={cfg.policy === value ? colors.primary : colors.textMuted}
                />
                <View style={{ flex: 1 }}>
                  <Text style={styles.optionTitle}>{title}</Text>
                  <Text style={styles.optionSub}>{sub}</Text>
                </View>
              </TouchableOpacity>
            ))}
            <View style={styles.rowBetween}>
              <View style={{ flex: 1 }}>
                <Text style={styles.optionTitle}>Reply &quot;verified&quot; by SMS</Text>
                <Text style={styles.optionSub}>
                  The gateway sends one confirmation SMS back. Costs one SMS per verification.
                </Text>
              </View>
              <Switch
                value={cfg.auto_reply}
                onValueChange={(v) => patch({ auto_reply: v })}
                disabled={saving}
                testID="sms-gw-autoreply"
              />
            </View>
          </View>

          {/* Configuration test */}
          <Text style={styles.sectionLabel}>CONFIGURATION TEST</Text>
          <View style={styles.card}>
            <Text style={styles.cardBody}>
              Sends one real SMS through the gateway phone to check the key, subscription and
              device. It proves the outgoing path only — it does not verify any customer.
            </Text>
            <View style={styles.inputRow}>
              <Text style={styles.prefix}>+91</Text>
              <TextInput
                value={testTo}
                onChangeText={(v) => setTestTo(v.replace(/\D/g, "").slice(0, 10))}
                placeholder="Send test to"
                placeholderTextColor={colors.textMuted}
                keyboardType="number-pad"
                maxLength={10}
                style={styles.input}
                testID="sms-gw-test-to"
              />
            </View>
            <TouchableOpacity
              onPress={testSend}
              disabled={testing}
              style={[styles.primaryBtn, testing && { opacity: 0.6 }]}
              testID="sms-gw-test-send"
            >
              {testing ? <ActivityIndicator color={colors.primaryFg} size="small" />
                : <Text style={styles.primaryBtnText}>Send test SMS</Text>}
            </TouchableOpacity>
            {result ? <Text style={styles.result} testID="sms-gw-result">{result}</Text> : null}
          </View>

          <Text style={styles.footnote}>
            Development and testing only. Actual delivery depends on the gateway SIM&apos;s carrier
            plan, and the provider&apos;s delivery callback arrives once and is never retried.
            {Platform.OS === "web" ? " The SMS composer itself only opens on a real phone." : ""}
          </Text>
        </ScrollView>
      )}
    </SafeAreaView>
  );
}

function Stat({ label, value }: { label: string; value: string }) {
  return (
    <View style={styles.stat}>
      <Text style={styles.statValue}>{value}</Text>
      <Text style={styles.statLabel}>{label}</Text>
    </View>
  );
}

const styles = StyleSheet.create({
  safe: { flex: 1, backgroundColor: colors.background },
  header: {
    flexDirection: "row", alignItems: "center", justifyContent: "space-between",
    paddingHorizontal: spacing.screen, paddingVertical: 10,
    borderBottomWidth: 1, borderBottomColor: colors.border, backgroundColor: colors.surface,
  },
  backBtn: { width: 44, height: 44, alignItems: "center", justifyContent: "center" },
  headerTitle: { fontSize: 16, fontWeight: "800", color: colors.textMain },
  body: { padding: spacing.screen, paddingBottom: 48 },
  sectionLabel: {
    fontSize: 10.5, fontWeight: "800", letterSpacing: 1.1, color: colors.textMuted,
    marginTop: 14, marginBottom: 8,
  },
  card: {
    backgroundColor: colors.surface, borderRadius: radii.card, borderWidth: 1,
    borderColor: colors.border, padding: 14, gap: 10,
  },
  cardTitle: { fontSize: 15, fontWeight: "800", color: colors.textMain },
  cardBody: { fontSize: 12, color: colors.textMuted, lineHeight: 17 },
  rowBetween: { flexDirection: "row", alignItems: "center", gap: 12 },
  statGrid: { flexDirection: "row", gap: 8 },
  stat: { flex: 1, backgroundColor: colors.surfaceMuted, borderRadius: radii.card, padding: 8, alignItems: "center" },
  statValue: { fontSize: 16, fontWeight: "900", color: colors.textMain },
  statLabel: { fontSize: 9.5, fontWeight: "700", color: colors.textMuted, letterSpacing: 0.4 },
  meta: { fontSize: 11.5, color: colors.textMuted },
  checkRow: { flexDirection: "row", alignItems: "center", gap: 9 },
  checkText: { flex: 1, fontSize: 12.5, color: colors.textMain, lineHeight: 17 },
  fieldLabel: { fontSize: 11, fontWeight: "800", color: colors.textMuted, letterSpacing: 0.4 },
  mono: {
    fontSize: 11.5, color: colors.textMain, backgroundColor: colors.surfaceMuted,
    borderRadius: 8, padding: 8,
  },
  inputRow: { flexDirection: "row", alignItems: "center", gap: 8 },
  prefix: {
    fontSize: 15, fontWeight: "800", color: colors.textMain, backgroundColor: colors.surfaceMuted,
    paddingHorizontal: 12, paddingVertical: 13, borderRadius: radii.input,
  },
  input: {
    flex: 1, borderWidth: 1, borderColor: colors.border, borderRadius: radii.input,
    paddingHorizontal: 12, minHeight: 46, fontSize: 15, color: colors.textMain,
    backgroundColor: colors.background,
  },
  primaryBtn: {
    flexDirection: "row", alignItems: "center", justifyContent: "center",
    backgroundColor: colors.primary, borderRadius: radii.button, minHeight: 46,
  },
  primaryBtnText: { fontSize: 13.5, fontWeight: "800", color: colors.primaryFg },
  linkBtn: { flexDirection: "row", alignItems: "center", gap: 6, minHeight: 40 },
  linkText: { fontSize: 12, fontWeight: "700", color: colors.primary },
  optionRow: { flexDirection: "row", alignItems: "center", gap: 10, minHeight: 48 },
  optionTitle: { fontSize: 13, fontWeight: "800", color: colors.textMain },
  optionSub: { fontSize: 11.5, color: colors.textMuted, lineHeight: 16 },
  result: { fontSize: 12, color: colors.textMain, lineHeight: 17 },
  footnote: { fontSize: 11, color: colors.textMuted, lineHeight: 16, marginTop: 16, fontStyle: "italic" },
});
