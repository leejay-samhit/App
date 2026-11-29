/** Image library → registration of photos stored before the library existed.
 *  Start / Pause / Resume / Retry failed, checkpoint and per-reason counts.
 *  "0 failed" is never shown as success while the job is not completed. */
import React, { useCallback, useEffect, useRef, useState } from "react";
import { Text, TouchableOpacity, View, StyleSheet } from "react-native";
import { Feather } from "@expo/vector-icons";
import { api, formatApiError } from "../api";
import { colors } from "../theme";
import { notify } from "../notify";
import { num, ui } from "./ui";

const STATE: Record<string, { t: string; c: string }> = {
  running: { t: "Registration in progress", c: colors.primary },
  pause_requested: { t: "Pausing…", c: colors.warning },
  paused: { t: "Paused", c: colors.warning },
  interrupted: { t: "Interrupted — resume to continue", c: colors.warning },
  failed: { t: "Failed — resume to continue", c: colors.error },
  completed: { t: "Successfully completed", c: colors.success },
  completed_with_failures: { t: "Partially completed — some photos failed", c: colors.warning },
  superseded: { t: "Not started — another registration was already running", c: colors.textMuted },
};

export function RegistrationPanel({ onChanged }: { onChanged?: () => void }) {
  const [d, setD] = useState<any>(null);
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);
  const [showFails, setShowFails] = useState<any[] | null>(null);
  const timer = useRef<any>(null);

  const load = useCallback(async () => {
    try { const { data } = await api.get("/admin/image-library/registration"); setD(data); setErr(""); return data; }
    catch (e) { setErr(formatApiError(e)); return null; }
  }, []);

  const poll = useCallback(() => {
    clearInterval(timer.current);
    timer.current = setInterval(async () => {
      const x = await load();
      if (x && x.current?.status !== "running") { clearInterval(timer.current); onChanged?.(); }
    }, 2000);
  }, [load, onChanged]);

  useEffect(() => {
    load().then((x) => { if (x?.current?.status === "running") poll(); });
    return () => clearInterval(timer.current);
  }, [load, poll]);

  const act = async (mode: "resume" | "new" | "retry_failed") => {
    setBusy(true);
    try { await api.post("/admin/image-library/jobs/backfill", { mode }); await load(); poll(); }
    catch (e) { notify("Couldn't start", formatApiError(e)); } finally { setBusy(false); }
  };
  const pause = async () => {
    try { await api.post(`/admin/image-library/jobs/${d.current.id}/pause`); poll(); }
    catch (e) { notify("Couldn't pause", formatApiError(e)); }
  };
  const fails = async () => {
    try { const { data } = await api.get("/admin/image-library/registration/failures"); setShowFails(data.items); }
    catch (e) { notify("Couldn't load", formatApiError(e)); }
  };

  if (err) return <View style={ui.card}><Text style={[ui.body, { color: colors.error }]} testID="reg-error">Could not read the registration status: {err}</Text></View>;
  if (!d) return <View style={ui.card}><Text style={ui.body}>Loading registration status…</Text></View>;
  const j = d.current;
  const st = j ? STATE[j.status] || STATE.failed : null;
  const running = j?.status === "running";
  const resumable = j && ["paused", "interrupted", "failed"].includes(j.status);
  const pct = j?.total_discovered ? Math.min(100, Math.round((j.checked / j.total_discovered) * 100)) : 0;
  const reasons = (o: any) => Object.entries(o || {}).map(([k, v]) => `${k}: ${num(v as number)}`).join(" · ");

  return (
    <View style={ui.card} testID="reg-panel">
      <Text style={ui.h2}>Register existing photos</Text>
      <Text style={ui.body}>
        {num(d.stored_files)} stored photo files · {num(d.registered)} registered · {num(d.unregistered)} not yet registered.
        Registration adds fingerprints, sizes and usage counts — photo links never change and nothing is downloaded again.
      </Text>
      {j ? (
        <View style={{ marginTop: 10 }} testID={`reg-job-${j.status}`}>
          <Text style={[ui.strong, { color: st!.c }]} testID="reg-status">{st!.t}{running ? ` · ${pct}%` : ""}</Text>
          <View style={s.bar}><View style={[s.fill, { width: `${j.status === "completed" ? 100 : pct}%` }]} /></View>
          <Text style={ui.body}>Discovered {num(j.total_discovered)} · checked {num(j.checked)} · registered {num(j.registered)} · already registered {num(j.already_registered)}</Text>
          <Text style={ui.body}>Skipped {num(j.skipped)}{j.skipped ? ` (${reasons(j.skip_reasons)})` : ""} · failed {num(j.failed)}{j.failed ? ` (${reasons(j.fail_reasons)})` : ""} · retries {num(j.retries)}</Text>
          <Text style={ui.mono} numberOfLines={1}>Checkpoint: {j.checkpoint || "start"}{j.last_batch ? ` · last batch ${j.last_batch.size} in ${j.last_batch.seconds}s` : ""}</Text>
          {j.last_success_at ? <Text style={ui.body}>Last successful batch: {new Date(j.last_success_at * 1000).toLocaleString()}</Text> : null}
          {j.last_error && j.status !== "completed" ? <Text style={[ui.body, { color: colors.error }]} testID="reg-last-error">Last error: {j.last_error}</Text> : null}
        </View>
      ) : null}
      <View style={s.btns}>
        {running ? (
          <TouchableOpacity onPress={pause} style={ui.btnGhost} testID="reg-pause"><Feather name="pause" size={14} color={colors.textMain} /><Text style={ui.btnGhostText}>Pause</Text></TouchableOpacity>
        ) : resumable ? (
          <TouchableOpacity disabled={busy} onPress={() => act("resume")} style={[ui.btn, busy && ui.dim]} testID="reg-resume"><Feather name="play" size={14} color="#fff" /><Text style={ui.btnText}>Resume from checkpoint</Text></TouchableOpacity>
        ) : (
          <TouchableOpacity disabled={busy || !d.unregistered} onPress={() => act("new")} style={[ui.btn, (busy || !d.unregistered) && ui.dim]} testID="reg-start"><Feather name="play" size={14} color="#fff" /><Text style={ui.btnText}>{d.unregistered ? "Start registration" : "All photos registered"}</Text></TouchableOpacity>
        )}
        {!running && d.failures_open ? (
          <TouchableOpacity disabled={busy} onPress={() => act("retry_failed")} style={ui.btnGhost} testID="reg-retry"><Feather name="rotate-ccw" size={14} color={colors.textMain} /><Text style={ui.btnGhostText}>Retry {num(d.failures_open)} failed</Text></TouchableOpacity>
        ) : null}
        {d.failures_open ? (
          <TouchableOpacity onPress={fails} style={ui.btnGhost} testID="reg-failures"><Text style={ui.btnGhostText}>Details</Text></TouchableOpacity>
        ) : null}
      </View>
      {showFails ? showFails.slice(0, 20).map((f) => (
        <Text key={f.key} style={ui.mono} numberOfLines={2}>{f.key.slice(0, 14)}… · {f.kind} · {f.reason}</Text>
      )) : null}
      {d.history?.length > 1 ? (
        <View style={{ marginTop: 10 }}>
          <Text style={ui.strong}>History</Text>
          {d.history.slice(1, 5).map((h: any) => (
            <Text key={h.id} style={ui.body}>{new Date(h.started_at * 1000).toLocaleString()} · {(STATE[h.status] || STATE.failed).t} · {num(h.registered)} registered</Text>
          ))}
        </View>
      ) : null}
    </View>
  );
}

const s = StyleSheet.create({
  bar: { height: 8, borderRadius: 4, backgroundColor: colors.surfaceMuted, marginVertical: 6, overflow: "hidden" },
  fill: { height: 8, backgroundColor: colors.primary },
  btns: { flexDirection: "row", flexWrap: "wrap", gap: 8, marginTop: 12 },
});
