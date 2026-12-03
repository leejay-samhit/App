/**
 * Friends verification gate (BUG-003, Dec 2026).
 *
 * Reads the SERVER's verification picture (/verification/binding-status — the
 * same one Secure Chat Verification uses; no second system) and, while Chat
 * is paused for this phone, shows a guidance card instead of the chat list.
 * The backend refuses chat APIs on its own (routes/chat.py require_comm_read),
 * so this card is guidance, not the security boundary.
 */
import React, { useCallback, useEffect, useRef, useState } from "react";
import { AppState, ScrollView, StyleSheet, Text, View } from "react-native";
import { Feather } from "@expo/vector-icons";
import { useRouter } from "expo-router";
import { api } from "./api";
import { useAuth } from "./auth";
import { loadDeviceCreds } from "./device-binding";
import { colors } from "./theme";
import { GlassHero, PremiumCard, PrimaryButton, StatusChip, StepProgress, StepState } from "./ui/premium";

export type BindingStatus = {
  enforced: boolean;
  communication_allowed: boolean;
  missing: string[];
  stages: {
    otply: { verified: boolean; mobile?: string };
    number: { verified: boolean };
    device: { required: boolean; bound: boolean };
    sim: { required: boolean; bound: boolean; last_invalid_reason?: string | null };
  };
};

export function useChatVerification() {
  const { user } = useAuth();
  const uid = (user as any)?.id as string | undefined;
  const [state, setState] = useState<BindingStatus | null>(null);
  const busy = useRef(false);
  const refresh = useCallback(async () => {
    if (!uid || busy.current) return;
    busy.current = true;
    try {
      await loadDeviceCreds(uid);
      const { data } = await api.get<BindingStatus>("/verification/binding-status");
      setState(data);
    } catch { /* keep the last known state */ } finally { busy.current = false; }
  }, [uid]);
  useEffect(() => { refresh(); }, [refresh]);
  // Finishing verification in another screen / coming back to the app unlocks Friends.
  useEffect(() => {
    const sub = AppState.addEventListener("change", (s) => { if (s === "active") refresh(); });
    return () => sub.remove();
  }, [refresh]);
  return { state, refresh, blocked: !!(state && state.enforced && !state.communication_allowed) };
}

export function ChatVerifyGate({ state, onRefresh }: { state: BindingStatus; onRefresh: () => void }) {
  const router = useRouter();
  const s = state.stages;
  const numberOk = s.otply.verified || s.number.verified;
  const steps: { key: string; title: string; icon: any; ok: boolean; required: boolean }[] = [
    { key: "number", title: "Mobile number", icon: "smartphone", ok: numberOk, required: true },
    { key: "device", title: "This device", icon: "cpu", ok: s.device.bound, required: s.device.required },
    { key: "sim", title: "SIM in this phone", icon: "radio", ok: s.sim.bound, required: s.sim.required },
  ];
  const failed = !!s.sim.last_invalid_reason && !s.sim.bound;
  const next = steps.find((x) => x.required && !x.ok);
  const go = () => router.push((next?.key === "number" ? "/personal-info" : "/secure-verification") as any);
  const chip = (x: typeof steps[number]): StepState =>
    x.ok ? "done" : !x.required ? "off" : x.key === "sim" && failed ? "retry" : "needed";

  return (
    <ScrollView contentContainerStyle={st.body} testID="friends-verify-gate">
      <GlassHero icon="shield" title="Verify your account to use Chat"
        subtitle="Complete the security checks below to start conversations. Shopping, Wallet and Orders remain available.">
        <StepProgress done={steps.filter((x) => x.required && x.ok).length} total={steps.filter((x) => x.required).length} light />
      </GlassHero>
      <PremiumCard style={{ paddingVertical: 4, paddingHorizontal: 0 }}>
        {steps.map((x, i) => (
          <View key={x.key} style={[st.row, i < 2 && st.divider]} testID={`friends-verify-step-${x.key}`}>
            <View style={[st.tile, x.ok && { backgroundColor: colors.success }]}>
              <Feather name={x.ok ? "check" : x.icon} size={16} color={x.ok ? colors.primaryFg : colors.primary} />
            </View>
            <Text style={st.title}>{i + 1}. {x.title}</Text>
            <StatusChip state={chip(x)} />
          </View>
        ))}
      </PremiumCard>
      {failed && s.sim.last_invalid_reason === "reverify_sender_required" ? (
        <PremiumCard testID="friends-verify-reverify-notice" style={{ gap: 6 }}>
          <Text style={st.title}>We made SIM verification safer</Text>
          <Text style={st.notice}>
            Your earlier SIM check was cancelled because it only showed that a code reached a phone, and codes can be
            forwarded. It now needs one SMS sent from the SIM with your registered number. Shopping, Wallet and Orders
            are not affected.
          </Text>
        </PremiumCard>
      ) : failed ? (
        <Text style={st.fail} testID="friends-verify-failed">The last SIM check didn&apos;t pass. Open verification to try again.</Text>
      ) : null}
      <PrimaryButton label={next ? `Complete verification · ${next.title}` : "Complete verification"} icon="arrow-right"
        onPress={go} testID="friends-verify-go" />
      <PrimaryButton label="I've finished — check again" variant="outline" icon="refresh-cw" onPress={onRefresh}
        testID="friends-verify-refresh" />
    </ScrollView>
  );
}

const st = StyleSheet.create({
  body: { padding: 16, gap: 14, paddingBottom: 40 },
  row: { flexDirection: "row", alignItems: "center", gap: 12, paddingHorizontal: 14, minHeight: 60 },
  divider: { borderBottomWidth: StyleSheet.hairlineWidth, borderBottomColor: colors.border },
  tile: { width: 34, height: 34, borderRadius: 10, alignItems: "center", justifyContent: "center", backgroundColor: colors.brand100 },
  title: { flex: 1, fontSize: 14.5, fontWeight: "700", color: colors.textMain },
  fail: { fontSize: 13, color: colors.error, fontWeight: "600" },
  notice: { fontSize: 13, color: colors.textMuted, lineHeight: 19 },
});
