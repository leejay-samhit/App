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
  Platform, Linking, RefreshControl, TextInput,
} from "react-native";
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
  const [phase, setPhase] = useState<"idle" | "sending" | "waiting" | "confirming" | "timeout" | "failed" | "done">("idle");
  const [manualCode, setManualCode] = useState("");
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
      autoId.current = null; setManualCode("");
      setPhase("done");
      await load();
    } catch (e: any) {
      const c = e?.response?.data?.detail?.code;
      setMsg(formatApiError(e));
      // A wrong typed code can be retyped; anything else needs a fresh start.
      if (c === "invalid_code" && !/Too many/.test(formatApiError(e))) setPhase("timeout");
      else { autoId.current = null; setPhase("failed"); await load(); }
    }
  };

  useEffect(() => {
    const sub = onSmsRetrieved((r) => {
      if (!autoId.current) return;
      if (r.status === "ok" && r.code) submitCode(r.code);
      else { stop(); setPhase("timeout"); }
    });
    return () => sub.remove();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const startAuto = async () => {
    if (!picked) { setMsg("Choose the SIM that holds your registered number."); return; }
    if (busy || phase === "sending" || phase === "waiting" || phase === "confirming") return;
    const hash = getAppHash();
    if (!hash) return start();                          // cannot compute the hash → Messages fallback
    setBusy(true); setMsg(""); setManualCode(""); setPhase("sending");
    try {
      const listening = await startSmsRetriever();      // listen BEFORE the code is sent
      const reading = await readSimsForServer();
      const { data } = await api.post<any>("/sim-binding/auto-start", { sim: picked, reading, app_hash: hash });
      autoId.current = data.challenge_id;
      stop();
      if (!listening) { setPhase("timeout"); return; }  // Play services unavailable → type the code
      setPhase("waiting");
      waitTimer.current = setTimeout(() => { if (autoId.current) setPhase("timeout"); }, 120000);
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

  const Step = ({ n, title, ok, required, children, testID }: any) => (
    <View style={styles.card} testID={testID}>
      <View style={styles.stepHead}>
        <View style={[styles.badge, { backgroundColor: ok ? colors.success : colors.surfaceMuted }]}>
          {ok ? <Feather name="check" size={14} color={colors.primaryFg} />
            : <Text style={styles.badgeText}>{n}</Text>}
        </View>
        <Text style={styles.stepTitle}>{title}</Text>
        <Text style={[styles.pill, { color: ok ? colors.success : colors.textMuted }]}>
          {ok ? "Done" : required ? "Needed" : "Not required now"}
        </Text>
      </View>
      {children}
    </View>
  );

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
          <View style={[styles.banner, { borderColor: st.communication_allowed ? colors.success : colors.warning }]}
            testID="secure-verify-summary">
            <Feather name={st.communication_allowed ? "shield" : "alert-triangle"} size={18}
              color={st.communication_allowed ? colors.success : colors.warning} />
            <Text style={styles.bannerText}>
              {st.communication_allowed
                ? "Chat is open on this phone."
                : "Chat is paused on this phone until the steps below are done. Shopping, wallet and orders work as usual."}
            </Text>
          </View>

          <Step n={1} title="Mobile number" ok={s.otply.verified || s.number.verified} required={st.enforced} testID="step-number">
            <Text style={styles.body2}>
              {s.number.verified ? `Verified · ${s.otply.mobile}` : "Verify your number with a WhatsApp code."}
            </Text>
            {!s.number.verified ? (
              <TouchableOpacity style={styles.btn} onPress={() => router.push("/personal-info" as any)} testID="step-number-go">
                <Text style={styles.btnText}>Verify number</Text>
              </TouchableOpacity>
            ) : null}
          </Step>

          <Step n={2} title="This device" ok={s.device.bound} required={s.device.required} testID="step-device">
            <Text style={styles.body2}>
              {s.device.bound ? "This phone is authorised for your account."
                : "Authorise this phone. Each phone you use is checked on its own."}
            </Text>
            {!s.device.bound ? (
              <TouchableOpacity style={styles.btn} onPress={authorise} disabled={busy} testID="step-device-go">
                {busy ? <ActivityIndicator color={colors.primary} /> : <Text style={styles.btnText}>Authorise this device</Text>}
              </TouchableOpacity>
            ) : null}
          </Step>

          <Step n={3} title="SIM in this phone" ok={s.sim.bound} required={s.sim.required} testID="step-sim">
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
                <Text style={styles.body2}>
                  To see SIM 1 / SIM 2, Slangcart needs the Phone permission. We only check which SIMs are
                  active — never your calls, messages or phone identifiers.
                </Text>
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
                          <Text style={styles.warn} testID="step-sim-failed">Verification failed. Please try again.</Text>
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
                    ) : phase === "timeout" ? (
                      <View style={styles.wait} testID="step-sim-timeout">
                        <Text style={styles.body2}>
                          The code didn&apos;t arrive automatically. If you received it, enter it below, or try again.
                        </Text>
                        <TextInput value={manualCode} onChangeText={(t) => setManualCode(t.replace(/\D/g, "").slice(0, 6))}
                          keyboardType="number-pad" maxLength={6} placeholder="6-digit code"
                          placeholderTextColor={colors.textMuted} style={styles.codeInput}
                          autoComplete="sms-otp" textContentType="oneTimeCode" testID="step-sim-code" />
                        <TouchableOpacity style={[styles.btnSolid, manualCode.length !== 6 && { opacity: 0.6 }]}
                          disabled={manualCode.length !== 6} onPress={() => submitCode(manualCode)} testID="step-sim-code-go">
                          <Text style={styles.btnSolidText}>Confirm code</Text>
                        </TouchableOpacity>
                        <TouchableOpacity style={styles.btn} onPress={startAuto} disabled={busy} testID="step-sim-retry">
                          <Text style={styles.btnText}>Send a new code</Text>
                        </TouchableOpacity>
                      </View>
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

          {msg ? <Text style={styles.error} testID="secure-verify-error">{msg}</Text> : null}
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
  codeInput: { minHeight: 48, borderRadius: radii.button, borderWidth: 1, borderColor: colors.border,
    paddingHorizontal: 14, fontSize: 18, letterSpacing: 4, color: colors.textMain, backgroundColor: colors.surface },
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
