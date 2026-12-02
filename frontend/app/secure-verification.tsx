/**
 * Secure chat verification (Jun 2027) — three separate checks:
 *   1. Mobile number  (WhatsApp code via OTPly)
 *   2. This device    (this Slangcart installation is authorised)
 *   3. SIM in phone   One tap: the central gateway texts a code to the
 *                      registered number, Google's SMS Retriever hands it to
 *                      this app (no SMS permission), the app submits it with a
 *                      fresh SIM reading and the SERVER decides. Proves the
 *                      number's SMS reached this phone — not which slot.
 *                      Older builds without the Retriever fall back to the
 *                      customer sending an SMS from Messages.
 * Every result shown here comes from the server. Shopping, wallet, orders,
 * KYC and profile never depend on this screen.
 */
import React, { useCallback, useEffect, useRef, useState } from "react";
import {
  View, Text, StyleSheet, ScrollView, TouchableOpacity, ActivityIndicator,
  Platform, Linking, RefreshControl,
} from "react-native";
import { GlassHero, PremiumCard, PrimaryButton, StatusChip, StepProgress, StepState } from "../src/ui/premium";
import { SafeAreaView } from "react-native-safe-area-context";
import { Feather } from "@expo/vector-icons";
import { useRouter } from "expo-router";

import { api, formatApiError } from "../src/api";
import { useAuth } from "../src/auth";
import {
  checkPhonePermission, loadDeviceCreds, readSimsForServer, registerDevice,
  requestPhonePermission, PhonePermission,
} from "../src/device-binding";
import {
  isNativeAvailable, SimSub, isRetrieverAvailable, getAppHash, startSmsRetriever, stopSmsRetriever, onSmsRetrieved,
} from "../modules/sim-binding";
import { colors, radii, spacing } from "../src/theme";

type Status = {
  enforced: boolean;
  communication_allowed: boolean;
  missing: string[];
  stages: {
    otply: { verified: boolean; mobile: string };
    number: { verified: boolean };
    device: { required: boolean; bound: boolean };
    sim: { required: boolean; bound: boolean; slot_index: number | null; carrier: string | null;
           expires_at: string | null; last_invalid_reason: string | null };
  };
  sms_gateway_available: boolean;
  policy: { sim_binding_enabled: boolean; device_binding_enabled: boolean; enforce_comm: boolean };
};

const REASONS: Record<string, string> = {
  sim_removed: "The SIM was removed from this phone.",
  sim_changed: "A different SIM was detected in this phone.",
  sim_slot_changed: "The SIM moved to a different slot.",
  sim_absent_at_confirm: "The SIM wasn't in this phone when we checked.",
  sim_changed_at_confirm: "The selected SIM wasn't in this phone when we checked.",
  sim_bound_on_another_device: "Your SIM was verified on another phone.",
  device_revoked: "This device was removed from your account.",
  device_replaced: "This device was authorised again.",
  number_changed: "Your mobile number changed.",
  reverify_due: "It's time for your regular re-check.",
  admin_reverify: "Support asked for a fresh check.",
};

const slotLabel = (s: SimSub) => `SIM ${s.slot_index + 1}${s.is_esim ? " (eSIM)" : ""}`;

export default function SecureVerification() {
  const router = useRouter();
  const { user } = useAuth();
  const userId = (user as any)?.id as string | undefined;
  const [st, setSt] = useState<Status | null>(null);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState("");
  const [perm, setPerm] = useState<PhonePermission>("unsupported");
  const [sims, setSims] = useState<SimSub[]>([]);
  const [picked, setPicked] = useState<SimSub | null>(null);
  const [challenge, setChallenge] = useState<{ id: string; send_to: string; message: string } | null>(null);
  // BUG-002 (Dec 2026): no manual code entry — a failed or late SMS only
  // ever offers "Try again", and success is only what the server confirms.
  const [phase, setPhase] = useState<"idle" | "sending" | "waiting" | "confirming" | "failed" | "done">("idle");
  const poll = useRef<ReturnType<typeof setInterval> | null>(null);
  const waitTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const autoId = useRef<string | null>(null);

  const stop = () => {
    if (poll.current) { clearInterval(poll.current); poll.current = null; }
    if (waitTimer.current) { clearTimeout(waitTimer.current); waitTimer.current = null; }
  };
  useEffect(() => () => { stop(); stopSmsRetriever(); }, []);

  const load = useCallback(async () => {
    if (!userId) return;
    try {
      await loadDeviceCreds(userId);
      const { data } = await api.get<Status>("/verification/binding-status");
      setSt(data);
      const p = await checkPhonePermission();
      setPerm(p);
      if (p === "granted" && data.stages.device.bound) {
        const r = await readSimsForServer();
        setSims(r.subs);
        if (r.subs.length === 1) setPicked(r.subs[0]);
      }
    } catch (e) {
      setMsg(formatApiError(e));
    } finally { setLoading(false); }
  }, [userId]);

  useEffect(() => { load(); }, [load]);

  const authorise = async () => {
    if (!userId) return;
    setBusy(true); setMsg("");
    try { await registerDevice(api, userId); await load(); }
    catch (e) { setMsg(formatApiError(e)); }
    finally { setBusy(false); }
  };

  const askPermission = async () => {
    const p = await requestPhonePermission();
    setPerm(p);
    if (p === "granted") await load();
  };

  const openComposer = async (to: string, body: string) => {
    const url = `sms:${to}?body=${encodeURIComponent(body)}`;
    await Linking.openURL(url).catch(() => setMsg("Could not open the Messages app."));
  };

  const confirm = async (id: string) => {
    setPhase("confirming");
    try {
      // Re-read the SIMs NOW, on this phone, after the SMS arrived.
      const reading = await readSimsForServer();
      await api.post("/sim-binding/confirm", { challenge_id: id, reading });
      setChallenge(null); setPhase("idle"); setMsg("");
      await load();
    } catch (e) {
      setPhase("idle"); setChallenge(null);
      setMsg(formatApiError(e));
      await load();
    }
  };

  // ── One tap: Verify mobile → code sent → auto-read → server validates ──
  const submitCode = async (code: string) => {
    const id = autoId.current;
    if (!id) return;
    stop(); setPhase("confirming"); setMsg("");
    try {
      const reading = await readSimsForServer();      // re-read the SIMs NOW, on this phone
      await api.post("/sim-binding/auto-confirm", { challenge_id: id, code, reading });
      autoId.current = null;
      setPhase("done");
      await load();
    } catch (e: any) {
      setMsg(formatApiError(e));
      autoId.current = null; setPhase("failed"); await load();
    }
  };

  useEffect(() => {
    const sub = onSmsRetrieved((r) => {
      if (!autoId.current) return;
      if (r.status === "ok" && r.code) submitCode(r.code);
      else {
        stop(); autoId.current = null; setPhase("failed");
        setMsg(r.status === "timeout" ? "The verification SMS didn't arrive in time." : "The verification SMS couldn't be read on this phone.");
      }
    });
    return () => sub.remove();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const startAuto = async () => {
    if (!picked) { setMsg("Choose the SIM that holds your registered number."); return; }
    if (busy || phase === "sending" || phase === "waiting" || phase === "confirming") return;
    const hash = getAppHash();
    if (!hash) return start();                          // cannot compute the hash → Messages fallback
    setBusy(true); setMsg(""); setPhase("sending");
    try {
      const listening = await startSmsRetriever();      // listen BEFORE the code is sent
      const reading = await readSimsForServer();
      const { data } = await api.post<any>("/sim-binding/auto-start", { sim: picked, reading, app_hash: hash });
      autoId.current = data.challenge_id;
      stop();
      if (!listening) {                                 // Play services refused — nothing can be read
        autoId.current = null; setPhase("failed");
        setMsg("Automatic SMS reading isn't available on this phone. Update Google Play services, then try again.");
        return;
      }
      setPhase("waiting");
      waitTimer.current = setTimeout(() => {
        if (autoId.current) { stopSmsRetriever(); autoId.current = null; setPhase("failed"); setMsg("The verification SMS didn't arrive in time."); }
      }, 120000);
    } catch (e) {
      stopSmsRetriever();
      autoId.current = null;
      setPhase("failed");
      setMsg(formatApiError(e));
    } finally { setBusy(false); }
  };

  const start = async () => {
    if (!picked) { setMsg("Choose the SIM that holds your registered number."); return; }
    setBusy(true); setMsg("");
    try {
      const reading = await readSimsForServer();
      const { data } = await api.post<any>("/sim-binding/start", { sim: picked, reading });
      setChallenge({ id: data.challenge_id, send_to: data.send_to, message: data.message });
      setPhase("waiting");
      await openComposer(data.send_to, data.message);
      stop();
      poll.current = setInterval(async () => {
        try {
          const { data: s } = await api.get<any>("/sim-binding/state", { params: { challenge_id: data.challenge_id } });
          if (s.status === "sms_received") { stop(); await confirm(data.challenge_id); }
          else if (s.status !== "pending") {
            stop(); setPhase("idle"); setChallenge(null);
            setMsg(s.status === "expired" ? "That code expired. Start again." : "This check was closed. Start again.");
          }
        } catch { /* keep polling */ }
      }, 3000);
    } catch (e) {
      setMsg(formatApiError(e));
    } finally { setBusy(false); }
  };

  const nativeOk = Platform.OS === "android" && isNativeAvailable();
  const s = st?.stages;

  const Step = ({ n, title, icon, desc, state, children, testID }: {
    n: number; title: string; icon: any; desc: string; state: StepState; children?: React.ReactNode; testID: string;
  }) => (
    <PremiumCard testID={testID} style={{ gap: 12 }}>
      <View style={styles.stepHead}>
        <View style={[styles.stepIcon, state === "done" && { backgroundColor: colors.success }]}>
          {state === "done" ? <Feather name="check" size={18} color={colors.primaryFg} />
            : <Feather name={icon} size={18} color={colors.primary} />}
        </View>
        <View style={{ flex: 1 }}>
          <Text style={styles.stepNo}>STEP {n}</Text>
          <Text style={styles.stepTitle}>{title}</Text>
        </View>
        <StatusChip state={state} testID={`${testID}-state`} />
      </View>
      <Text style={styles.body2}>{desc}</Text>
      {children}
    </PremiumCard>
  );

  const numberOk = !!(s && (s.otply.verified || s.number.verified));
  const simState: StepState = !s ? "needed" : s.sim.bound ? "done" : !s.sim.required ? "off"
    : phase === "sending" || phase === "confirming" ? "progress" : phase === "waiting" ? "waiting"
    : phase === "failed" ? "retry" : "needed";
  // Only the steps Slangcart currently requires count towards progress.
  const reqSteps = s ? [true, s.device.required, s.sim.required] : [true, true, true];
  const doneSteps = s ? [numberOk, s.device.bound, s.sim.bound] : [false, false, false];
  const totalCount = reqSteps.filter(Boolean).length;
  const doneCount = reqSteps.filter((r, i) => r && doneSteps[i]).length;
  const allDone = !!(st && s && st.communication_allowed && numberOk && (s.device.bound || !s.device.required) && (s.sim.bound || !s.sim.required));

  return (
    <SafeAreaView style={styles.safe} edges={["top", "bottom"]}>
      <View style={styles.header}>
        <TouchableOpacity onPress={() => router.back()} style={styles.backBtn} testID="secure-verify-back">
          <Feather name="arrow-left" size={20} color={colors.textMain} />
        </TouchableOpacity>
        <Text style={styles.headerTitle}>Secure chat verification</Text>
        <View style={styles.backBtn} />
      </View>

      {loading || !st || !s ? (
        <ActivityIndicator style={{ marginTop: 32 }} color={colors.primary} />
      ) : (
        <ScrollView contentContainerStyle={styles.body}
          refreshControl={<RefreshControl refreshing={false} onRefresh={load} />}>
          <GlassHero icon="shield" title="Secure your Chat"
            subtitle="Quick security checks keep chats safe from fake accounts."
            testID="secure-verify-hero">
            <StepProgress done={doneCount} total={totalCount} light />
          </GlassHero>

          {allDone ? (
            <PremiumCard testID="secure-verify-success" style={{ alignItems: "center", gap: 10 }}>
              <View style={[styles.stepIcon, { width: 56, height: 56, borderRadius: 28, backgroundColor: colors.success }]}>
                <Feather name="check" size={28} color={colors.primaryFg} />
              </View>
              <Text style={styles.stepTitle}>Your Chat is ready.</Text>
              <PrimaryButton label="Start chatting" icon="message-circle" onPress={() => router.replace("/(tabs)/chat" as any)}
                testID="secure-verify-start-chat" style={{ alignSelf: "stretch" }} />
            </PremiumCard>
          ) : (
            <View style={styles.info} testID="secure-verify-summary">
              <Feather name="info" size={16} color={colors.primary} />
              <Text style={styles.infoText}>
                Chat is temporarily paused. Complete the verification steps below to use Chat. Shopping, Wallet and Orders continue to work.
              </Text>
            </View>
          )}

          <Step n={1} title="Mobile number" icon="smartphone" state={numberOk ? "done" : "needed"} testID="step-number"
            desc={s.number.verified ? `Verified · ${s.otply.mobile}` : "Verify your number with a WhatsApp code."}>
            {!s.number.verified ? (
              <PrimaryButton label="Verify number" onPress={() => router.push("/personal-info" as any)} testID="step-number-go" />
            ) : null}
          </Step>

          <Step n={2} title="This device" icon="cpu" state={s.device.bound ? "done" : s.device.required ? "needed" : "off"} testID="step-device"
            desc={s.device.bound ? "This phone is authorised for your account." : "Authorise this phone. Each phone you use is checked on its own."}>
            {!s.device.bound ? (
              <PrimaryButton label="Authorise this device" onPress={authorise} busy={busy} disabled={!numberOk} testID="step-device-go" />
            ) : null}
          </Step>

          <Step n={3} title="SIM in this phone" icon="radio" state={simState} testID="step-sim"
            desc="We text a one-time code to your registered number and Slangcart reads it automatically on this phone — no typing.">
            {s.sim.bound ? (
              <Text style={styles.body2} testID="step-sim-done">
                {phase === "done" ? "Verification successful. " : ""}Confirmed on SIM {(s.sim.slot_index ?? 0) + 1}{s.sim.carrier ? ` · ${s.sim.carrier}` : ""}.
                {s.sim.expires_at ? ` Re-check due ${new Date(s.sim.expires_at).toLocaleDateString("en-IN")}.` : ""}
              </Text>
            ) : !st.policy.sim_binding_enabled ? (
              <Text style={styles.body2}>SIM check is not switched on for Slangcart right now.</Text>
            ) : !nativeOk ? (
              <Text style={styles.body2} testID="step-sim-unsupported">
                This needs the Slangcart Android app installed on the phone that holds your SIM.
              </Text>
            ) : !st.sms_gateway_available ? (
              <Text style={styles.body2}>SIM check is temporarily unavailable. Please try again later.</Text>
            ) : !s.device.bound ? (
              <Text style={styles.body2}>Authorise this device first.</Text>
            ) : perm !== "granted" ? (
              <>
                <View style={styles.permBox} testID="step-sim-permission-info">
                  <Text style={styles.permTitle}>Why Slangcart asks for the Phone permission</Text>
                  <Text style={styles.small}>
                    • Used to: list the SIMs active in this phone (SIM 1 / SIM 2, carrier) and keep a one-way
                    fingerprint of the SIM you choose, so we notice if it&apos;s swapped.{"\n"}
                    • Never used to: read your calls, call log, contacts or SMS inbox, or make calls.{"\n"}
                    • You can refuse — shopping, wallet and orders keep working; only Chat stays paused.
                  </Text>
                </View>
                {perm === "blocked" ? (
                  <TouchableOpacity style={styles.btn} onPress={() => Linking.openSettings()} testID="step-sim-settings">
                    <Text style={styles.btnText}>Open app settings</Text>
                  </TouchableOpacity>
                ) : (
                  <TouchableOpacity style={styles.btn} onPress={askPermission} testID="step-sim-permission">
                    <Text style={styles.btnText}>Allow and continue</Text>
                  </TouchableOpacity>
                )}
              </>
            ) : (
              <>
                {s.sim.last_invalid_reason ? (
                  <Text style={styles.warn}>{REASONS[s.sim.last_invalid_reason] || "Please verify again."}</Text>
                ) : null}
                {sims.length === 0 ? (
                  <Text style={styles.body2}>No active SIM found in this phone. Insert the SIM with {s.otply.mobile}.</Text>
                ) : (
                  <>
                    <Text style={styles.body2}>Which SIM has {s.otply.mobile}?</Text>
                    <View style={styles.simRow}>
                      {sims.map((x) => (
                        <TouchableOpacity key={x.sim_fp} onPress={() => setPicked(x)}
                          style={[styles.simBtn, picked?.sim_fp === x.sim_fp && styles.simBtnOn]}
                          testID={`sim-slot-${x.slot_index}`}>
                          <Text style={styles.simTitle}>{slotLabel(x)}</Text>
                          <Text style={styles.simSub}>{x.carrier || "Unknown carrier"}</Text>
                        </TouchableOpacity>
                      ))}
                    </View>
                    {phase === "idle" || phase === "done" || phase === "failed" ? (
                      <>
                        {phase === "failed" ? (
                          <Text style={styles.warn} testID="step-sim-failed">Verification failed{msg ? `: ${msg}` : "."} Please try again.</Text>
                        ) : null}
                        {!isRetrieverAvailable() ? (
                          <Text style={styles.small}>
                            We&apos;ll open Messages with a one-time code. Press Send there, choosing the same SIM.
                            Standard SMS charges apply.
                          </Text>
                        ) : null}
                        <TouchableOpacity style={[styles.btnSolid, busy && { opacity: 0.6 }]}
                          onPress={isRetrieverAvailable() ? startAuto : start}
                          disabled={busy} testID="step-sim-go">
                          {busy ? <ActivityIndicator color={colors.primaryFg} />
                            : <Text style={styles.btnSolidText}>{phase === "failed" ? "Try again" : "Verify mobile"}</Text>}
                        </TouchableOpacity>
                      </>
                    ) : (
                      <View style={styles.wait} testID="step-sim-progress">
                        <ActivityIndicator color={colors.primary} />
                        <Text style={styles.body2}>
                          {phase === "sending" ? "Sending verification request…"
                            : phase === "confirming" ? "Checking your verification…"
                            : isRetrieverAvailable() ? "Waiting for verification… this usually takes a few seconds."
                            : "Waiting for your SMS… keep the SIM in this phone."}
                        </Text>
                        {challenge && phase === "waiting" && !isRetrieverAvailable() ? (
                          <TouchableOpacity style={styles.btn} onPress={() => openComposer(challenge.send_to, challenge.message)} testID="step-sim-reopen">
                            <Text style={styles.btnText}>Open Messages again</Text>
                          </TouchableOpacity>
                        ) : null}
                      </View>
                    )}
                  </>
                )}
              </>
            )}
          </Step>

          {msg && phase !== "failed" ? <Text style={styles.error} testID="secure-verify-error">{msg}</Text> : null}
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
  body: { padding: spacing.md, gap: 14, paddingBottom: 40 },
  banner: { flexDirection: "row", gap: 10, alignItems: "center", padding: 14,
    borderRadius: radii.card, borderWidth: 1.5, backgroundColor: colors.surface },
  bannerText: { flex: 1, fontSize: 13, color: colors.textMain, lineHeight: 18 },
  card: { backgroundColor: colors.surface, borderRadius: radii.card, padding: 16, gap: 10,
    borderWidth: StyleSheet.hairlineWidth, borderColor: colors.border },
  stepHead: { flexDirection: "row", alignItems: "center", gap: 10 },
  badge: { width: 26, height: 26, borderRadius: 13, alignItems: "center", justifyContent: "center" },
  badgeText: { fontSize: 12, fontWeight: "800", color: colors.textMain },
  stepTitle: { flex: 1, fontSize: 15, fontWeight: "800", color: colors.textMain },
  pill: { fontSize: 12, fontWeight: "700" },
  body2: { fontSize: 13, color: colors.textMuted, lineHeight: 18 },
  small: { fontSize: 12, color: colors.textMuted, lineHeight: 17 },
  warn: { fontSize: 13, color: colors.warning, fontWeight: "700" },
  error: { fontSize: 13, color: colors.error, textAlign: "center" },
  btn: { minHeight: 46, borderRadius: radii.button, borderWidth: 1.5, borderColor: colors.primary,
    alignItems: "center", justifyContent: "center" },
  btnText: { fontSize: 14, fontWeight: "800", color: colors.primary },
  stepIcon: { width: 40, height: 40, borderRadius: 12, alignItems: "center", justifyContent: "center", backgroundColor: colors.brand100 },
  stepNo: { fontSize: 10.5, fontWeight: "800", letterSpacing: 1.2, color: colors.textMuted },
  info: { flexDirection: "row", gap: 10, alignItems: "flex-start", padding: 14, borderRadius: 16, backgroundColor: colors.brand100 },
  infoText: { flex: 1, fontSize: 13, color: colors.textMain, lineHeight: 19 },
  permBox: { padding: 12, borderRadius: 14, backgroundColor: colors.surfaceMuted, gap: 6 },
  permTitle: { fontSize: 13, fontWeight: "800", color: colors.textMain },
  btnSolid: { minHeight: 48, borderRadius: radii.button, backgroundColor: colors.primary,
    alignItems: "center", justifyContent: "center" },
  btnSolidText: { fontSize: 15, fontWeight: "800", color: colors.primaryFg },
  simRow: { flexDirection: "row", gap: 10 },
  simBtn: { flex: 1, minHeight: 64, borderRadius: radii.input, borderWidth: 1.5, borderColor: colors.border,
    padding: 12, justifyContent: "center" },
  simBtnOn: { borderColor: colors.primary, backgroundColor: colors.surfaceMuted },
  simTitle: { fontSize: 14, fontWeight: "800", color: colors.textMain },
  simSub: { fontSize: 12, color: colors.textMuted, marginTop: 2 },
  wait: { gap: 10, alignItems: "center" },
});
