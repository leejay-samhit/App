/** Image library → Overview: the latest twice-daily photo health summary. Read-only. */
import React, { useCallback, useEffect, useState } from "react";
import { ActivityIndicator, Text, TouchableOpacity, View } from "react-native";
import { Feather } from "@expo/vector-icons";
import { api, formatApiError } from "../api";
import { colors } from "../theme";
import { fmtBytes, num, ui } from "./ui";

export function HealthCard() {
  const [d, setD] = useState<any>(null);
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);
  const load = useCallback(async () => {
    try { const { data } = await api.get("/admin/image-library/health"); setD(data); setErr(""); } catch (e) { setErr(formatApiError(e)); }
  }, []);
  useEffect(() => { load(); }, [load]);
  const runNow = async () => {
    setBusy(true);
    try { const { data } = await api.post("/admin/image-library/health/run"); setD((x: any) => ({ ...(x || {}), latest: data })); setErr(""); }
    catch (e) { setErr(formatApiError(e)); } finally { setBusy(false); }
  };

  const s = d?.latest?.summary;
  const row = (icon: any, label: string, value: string, warn: boolean, id: string) => (
    <View style={[ui.row, { marginTop: 6 }]} testID={id}>
      <Feather name={icon} size={14} color={warn ? colors.warning : colors.success} />
      <Text style={[ui.body, { flex: 1 }]}>{label}</Text>
      <Text style={[ui.strong, warn && { color: colors.warning }]}>{value}</Text>
    </View>
  );
  return (
    <View style={ui.card} testID="health-card">
      <Text style={ui.h2}>Photo health</Text>
      <Text style={ui.body}>Checked automatically at {(d?.schedule || ["9 AM", "8 PM"]).join(" and ")} (India time). Admins get an in-app notification. Nothing is deleted.</Text>
      {err ? <Text style={[ui.body, { color: colors.error, marginTop: 8 }]} testID="health-error">{err}</Text> : null}
      {!d && !err ? <ActivityIndicator color={colors.primary} style={{ marginTop: 10 }} /> : null}
      {d && !s ? <Text style={[ui.body, { marginTop: 8 }]} testID="health-none">No summary yet — the first one arrives at the next scheduled time, or run it now.</Text> : null}
      {s ? (
        <View style={{ marginTop: 6 }}>
          <Text style={ui.body} testID="health-when">
            {d.latest.label === "on demand" ? "Run on demand" : `${d.latest.label} summary`} · {new Date(d.latest.finished_at * 1000).toLocaleString()}
          </Text>
          {row("link", "Failed photo links", `${num(s.failed_links.count)}${s.failed_links.new_24h ? ` (+${num(s.failed_links.new_24h)} in 24 h)` : ""}`, !!s.failed_links.count, "health-failed")}
          {row("image", "Products with a missing photo", num(s.broken_products.count), !!s.broken_products.count, "health-broken")}
          {row("trash-2", `Unused photos (older than ${s.unused.grace_days} days)`, `${num(s.unused.count)}${s.unused.bytes ? ` · ${fmtBytes(s.unused.bytes)}` : ""}`, !!s.unused.count, "health-unused")}
          {row("eye", "Look-alikes waiting for review", num(s.pending_review), !!s.pending_review, "health-review")}
          {row("help-circle", "Photos not registered", num(s.unregistered), !!s.unregistered, "health-unreg")}
          {s.broken_products.samples?.slice(0, 3).map((p: any) => (
            <Text key={p.product_id} style={ui.mono} numberOfLines={1}>• {p.name || p.product_id} — {p.missing} missing</Text>
          ))}
          {s.failed_links.samples?.slice(0, 3).map((f: any, i: number) => (
            <Text key={i} style={ui.mono} numberOfLines={1}>• {f.source_url}</Text>
          ))}
          <Text style={[ui.body, { marginTop: 6 }]}>Review unused photos in the Storage tab before any cleanup.</Text>
        </View>
      ) : null}
      <TouchableOpacity disabled={busy} onPress={runNow} style={[ui.btnGhost, { marginTop: 12 }, busy && ui.dim]} testID="health-run">
        <Feather name="activity" size={14} color={colors.textMain} />
        <Text style={ui.btnGhostText}>{busy ? "Checking…" : "Check now"}</Text>
      </TouchableOpacity>
    </View>
  );
}
