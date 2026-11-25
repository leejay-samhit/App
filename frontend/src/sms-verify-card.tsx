/**
 * Verify a mobile number by SMS from the customer's own handset (Jun-2027).
 *
 * How it works, and why it is trustworthy:
 *   1. The backend mints a one-time challenge and tells us the gateway SIM
 *      number plus the exact text to send. We never see any gateway key.
 *   2. We open the phone's SMS composer prefilled with "SC LOGIN <code>".
 *      The customer presses Send themselves — we cannot send it for them.
 *   3. The gateway phone receives that SMS and forwards it to the backend,
 *      which matches sender + challenge and only THEN marks the number
 *      verified. Opening the composer proves nothing, so this card keeps
 *      polling the backend and shows whatever the backend says.
 *
 * On web there is no native composer, so the destination and text are shown
 * for the customer to send from their phone by hand.
 */
import React, { useCallback, useEffect, useRef, useState } from "react";
import {
  View, Text, StyleSheet, TouchableOpacity, ActivityIndicator, Platform, Linking,
} from "react-native";
import { Feather } from "@expo/vector-icons";

import { api, formatApiError } from "./api";
import { colors, radii } from "./theme";

type Started = { challenge_id: string; send_to: string; message: string; expires_at: string };
type State = { status: string; reason?: string | null; user?: any };

export function SmsVerifyCard({
  mobile,
  onVerified,
  compact = false,
}: {
  /** 10-digit number the customer wants to prove. */
  mobile: string;
  onVerified: (user: any) => void | Promise<void>;
  compact?: boolean;
}) {
  const [busy, setBusy] = useState(false);
  const [started, setStarted] = useState<Started | null>(null);
  const [state, setState] = useState<State | null>(null);
  const [error, setError] = useState("");
  const poll = useRef<ReturnType<typeof setInterval> | null>(null);

  const stopPolling = useCallback(() => {
    if (poll.current) { clearInterval(poll.current); poll.current = null; }
  }, []);

  useEffect(() => stopPolling, [stopPolling]);

  const begin = async () => {
    const digits = (mobile || "").replace(/\D/g, "").slice(-10);
    if (digits.length !== 10) { setError("Enter your 10-digit mobile number first."); return; }
    setBusy(true); setError("");
    try {
      const { data } = await api.post<Started>("/me/mobile/sms-verify/start", { mobile: digits });
      setStarted(data);
      setState({ status: "pending" });
      if (Platform.OS !== "web") {
        // Android uses ?body=, iOS uses &body= after the first parameter;
        // both accept this form.
        const url = `sms:${data.send_to}${Platform.OS === "ios" ? "&" : "?"}body=${encodeURIComponent(data.message)}`;
        const ok = await Linking.canOpenURL(url).catch(() => false);
        if (ok) await Linking.openURL(url);
      }
      stopPolling();
      poll.current = setInterval(async () => {
        try {
          const { data: st } = await api.get<State>("/me/mobile/sms-verify/state");
          setState(st);
          if (st.status === "verified") {
            stopPolling();
            await onVerified(st.user);
          } else if (st.status === "expired" || st.status === "cancelled" || st.status === "conflict") {
            stopPolling();
          }
        } catch { /* a blip while polling is not a failure */ }
      }, 3000);
    } catch (e) {
      setError(formatApiError(e));
    } finally {
      setBusy(false);
    }
  };

  const cancel = async () => {
    stopPolling();
    try { await api.post("/me/mobile/sms-verify/cancel", {}); } catch { /* best effort */ }
    setStarted(null); setState(null);
  };

  const status = state?.status;

  return (
    <View style={[styles.card, compact && styles.cardCompact]} testID="sms-verify-card">
      <View style={styles.head}>
        <Feather name="message-square" size={16} color={colors.primary} />
        <Text style={styles.title}>Verify by SMS instead</Text>
      </View>

      {!started ? (
        <>
          <Text style={styles.body}>
            No WhatsApp? Send one SMS from this number and we&apos;ll verify it. Standard SMS
            charges from your operator apply.
          </Text>
          {error ? <Text style={styles.error} testID="sms-verify-error">{error}</Text> : null}
          <TouchableOpacity
            onPress={begin}
            disabled={busy}
            style={[styles.btn, busy && { opacity: 0.6 }]}
            testID="sms-verify-start"
          >
            {busy ? <ActivityIndicator size="small" color={colors.primary} />
              : <Feather name="send" size={15} color={colors.primary} />}
            <Text style={styles.btnText}>Verify by SMS</Text>
          </TouchableOpacity>
        </>
      ) : (
        <>
          <View style={styles.stepBox}>
            <Text style={styles.stepLabel}>SEND THIS SMS</Text>
            <Text style={styles.stepTo}>To: {started.send_to}</Text>
            <Text style={styles.stepMsg} selectable testID="sms-verify-message">{started.message}</Text>
          </View>
          <Text style={styles.body}>
            {Platform.OS === "web"
              ? "Open Messages on your phone, send exactly this text to the number above, then keep this page open."
              : "Your Messages app should be open with this text ready. Press Send there, then come back — this screen updates itself."}
          </Text>

          {status === "verified" ? (
            <View style={[styles.statusRow, { backgroundColor: colors.surfaceMuted }]} testID="sms-verify-done">
              <Feather name="check-circle" size={15} color={colors.success} />
              <Text style={styles.statusText}>Verified. Your number is confirmed.</Text>
            </View>
          ) : status === "expired" ? (
            <View style={styles.statusRow}>
              <Feather name="clock" size={15} color={colors.warning} />
              <Text style={styles.statusText}>That code expired. Start again to get a new one.</Text>
            </View>
          ) : status === "conflict" ? (
            <View style={styles.statusRow}>
              <Feather name="alert-circle" size={15} color={colors.error} />
              <Text style={styles.statusText}>
                This number was just claimed by another account. Try a different number.
              </Text>
            </View>
          ) : (
            <View style={styles.statusRow} testID="sms-verify-waiting">
              <ActivityIndicator size="small" color={colors.primary} />
              <Text style={styles.statusText}>
                Waiting for your SMS… this can take up to a minute.
              </Text>
            </View>
          )}

          {Platform.OS !== "web" && status !== "verified" ? (
            <TouchableOpacity
              onPress={async () => {
                const url = `sms:${started.send_to}${Platform.OS === "ios" ? "&" : "?"}body=${encodeURIComponent(started.message)}`;
                await Linking.openURL(url).catch(() => setError("Could not open the Messages app."));
              }}
              style={styles.btn}
              testID="sms-verify-reopen"
            >
              <Feather name="message-circle" size={15} color={colors.primary} />
              <Text style={styles.btnText}>Open Messages again</Text>
            </TouchableOpacity>
          ) : null}

          {status !== "verified" ? (
            <TouchableOpacity onPress={cancel} style={styles.linkBtn} testID="sms-verify-cancel">
              <Text style={styles.linkText}>Cancel and use the WhatsApp code</Text>
            </TouchableOpacity>
          ) : null}
        </>
      )}
    </View>
  );
}

const styles = StyleSheet.create({
  card: {
    backgroundColor: colors.surface, borderRadius: radii.card, padding: 14,
    borderWidth: StyleSheet.hairlineWidth, borderColor: colors.border, gap: 10,
  },
  cardCompact: { padding: 12 },
  head: { flexDirection: "row", alignItems: "center", gap: 8 },
  title: { fontSize: 14, fontWeight: "800", color: colors.textMain },
  body: { fontSize: 12, color: colors.textMuted, lineHeight: 17 },
  error: { fontSize: 12, color: colors.error },
  btn: {
    flexDirection: "row", alignItems: "center", justifyContent: "center", gap: 8,
    minHeight: 46, borderRadius: radii.button, borderWidth: 1.5, borderColor: colors.primary,
  },
  btnText: { fontSize: 13.5, fontWeight: "800", color: colors.primary },
  linkBtn: { minHeight: 44, alignItems: "center", justifyContent: "center" },
  linkText: { fontSize: 12.5, fontWeight: "700", color: colors.textMuted },
  stepBox: { backgroundColor: colors.surfaceMuted, borderRadius: radii.card, padding: 12, gap: 4 },
  stepLabel: { fontSize: 10, fontWeight: "800", letterSpacing: 1, color: colors.textMuted },
  stepTo: { fontSize: 12.5, fontWeight: "700", color: colors.textMain },
  stepMsg: { fontSize: 14, fontWeight: "800", color: colors.textMain, letterSpacing: 0.3 },
  statusRow: {
    flexDirection: "row", alignItems: "center", gap: 8,
    borderRadius: radii.card, paddingVertical: 8, paddingHorizontal: 10,
    backgroundColor: colors.surfaceMuted,
  },
  statusText: { flex: 1, fontSize: 12, color: colors.textMain, lineHeight: 17 },
});

/** Is SMS verification on, and should it be shown next to the WhatsApp code? */
export async function fetchVerificationMethods(): Promise<{
  whatsappAvailable: boolean;
  smsAvailable: boolean;
  smsPolicy: "fallback" | "always";
}> {
  try {
    const { data } = await api.get<any>("/verification/methods");
    return {
      whatsappAvailable: !!data?.whatsapp_otp?.available,
      smsAvailable: !!data?.sms_gateway?.available,
      smsPolicy: (data?.sms_gateway?.policy as "fallback" | "always") || "fallback",
    };
  } catch {
    return { whatsappAvailable: true, smsAvailable: false, smsPolicy: "fallback" };
  }
}
