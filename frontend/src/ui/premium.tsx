/**
 * Slangcart premium design system (Dec 2026) — "Modern Glass & Cards",
 * Slangcart Green + White. Shared by Profile, Secure Chat Verification,
 * Mobile Verification and the Friends verification card so they read as one
 * family. Every colour comes from the live palette (theme.ts / festival).
 * Icons: Feather — the same outline family Lucide was forked from.
 */
import React from "react";
import { ActivityIndicator, StyleProp, StyleSheet, Text, TouchableOpacity, View, ViewStyle } from "react-native";
import { LinearGradient } from "expo-linear-gradient";
import { Feather } from "@expo/vector-icons";
import { colors, withAlpha } from "../theme";

export type StepState = "done" | "needed" | "progress" | "waiting" | "failed" | "retry" | "off";

const CHIP: Record<StepState, { label: string; fg: () => string; bg: () => string; icon: any }> = {
  done: { label: "Done", fg: () => colors.success, bg: () => withAlpha(colors.success, 0.12), icon: "check" },
  needed: { label: "Needed", fg: () => colors.warning, bg: () => withAlpha(colors.warning, 0.14), icon: "alert-circle" },
  progress: { label: "In progress", fg: () => colors.primary, bg: () => withAlpha(colors.primary, 0.1), icon: "loader" },
  waiting: { label: "Waiting", fg: () => colors.primary, bg: () => withAlpha(colors.primary, 0.1), icon: "clock" },
  failed: { label: "Failed", fg: () => colors.error, bg: () => withAlpha(colors.error, 0.1), icon: "x-circle" },
  retry: { label: "Retry available", fg: () => colors.error, bg: () => withAlpha(colors.error, 0.1), icon: "rotate-ccw" },
  off: { label: "Not required", fg: () => colors.textMuted, bg: () => colors.surfaceMuted, icon: "minus" },
};

export function StatusChip({ state, testID }: { state: StepState; testID?: string }) {
  const c = CHIP[state];
  return (
    <View style={[s.chip, { backgroundColor: c.bg() }]} testID={testID}>
      <Feather name={c.icon} size={11} color={c.fg()} />
      <Text style={[s.chipText, { color: c.fg() }]}>{c.label}</Text>
    </View>
  );
}

/** Green gradient header with soft glass circles. */
export function GlassHero({ icon, title, subtitle, children, style, testID }: {
  icon?: any; title: string; subtitle?: string; children?: React.ReactNode; style?: StyleProp<ViewStyle>; testID?: string;
}) {
  return (
    <LinearGradient colors={[colors.primary, colors.brand500]} start={{ x: 0, y: 0 }} end={{ x: 1, y: 1 }}
      style={[s.hero, style]} testID={testID}>
      <View pointerEvents="none" style={[s.orb, { width: 180, height: 180, top: -70, right: -50 }]} />
      <View pointerEvents="none" style={[s.orb, { width: 110, height: 110, bottom: -40, left: -30 }]} />
      {icon ? (
        <View style={s.heroIcon}><Feather name={icon} size={24} color={colors.primaryFg} /></View>
      ) : null}
      <Text style={s.heroTitle}>{title}</Text>
      {subtitle ? <Text style={s.heroSub}>{subtitle}</Text> : null}
      {children}
    </LinearGradient>
  );
}

export function PremiumCard({ children, style, testID }: { children: React.ReactNode; style?: StyleProp<ViewStyle>; testID?: string }) {
  return <View style={[s.card, style]} testID={testID}>{children}</View>;
}

/** Row inside a menu card: tinted icon tile, title, subtitle, optional chip. */
export function MenuRow({ icon, title, subtitle, onPress, tint, right, testID, last }: {
  icon: any; title: string; subtitle?: string; onPress: () => void; tint?: string; right?: React.ReactNode; testID?: string; last?: boolean;
}) {
  const t = tint || colors.primary;
  return (
    <TouchableOpacity onPress={onPress} activeOpacity={0.75} style={[s.row, !last && s.rowDivider]} testID={testID}>
      <View style={[s.tile, { backgroundColor: withAlpha(t, 0.12) }]}><Feather name={icon} size={18} color={t} /></View>
      <View style={{ flex: 1 }}>
        <Text style={s.rowTitle}>{title}</Text>
        {subtitle ? <Text style={s.rowSub} numberOfLines={1}>{subtitle}</Text> : null}
      </View>
      {right}
      <Feather name="chevron-right" size={18} color={colors.textMuted} />
    </TouchableOpacity>
  );
}

export function PrimaryButton({ label, onPress, busy, disabled, icon, testID, variant = "solid", style }: {
  label: string; onPress: () => void; busy?: boolean; disabled?: boolean; icon?: any; testID?: string;
  variant?: "solid" | "outline"; style?: StyleProp<ViewStyle>;
}) {
  const solid = variant === "solid";
  const off = disabled || busy;
  return (
    <TouchableOpacity onPress={onPress} disabled={off} activeOpacity={0.85} testID={testID}
      style={[s.btn, solid ? { backgroundColor: colors.primary } : s.btnOutline, off && { opacity: 0.55 }, style]}>
      {busy ? <ActivityIndicator color={solid ? colors.primaryFg : colors.primary} /> : (
        <>
          {icon ? <Feather name={icon} size={16} color={solid ? colors.primaryFg : colors.primary} /> : null}
          <Text style={[s.btnText, { color: solid ? colors.primaryFg : colors.primary }]}>{label}</Text>
        </>
      )}
    </TouchableOpacity>
  );
}

/** "2 of 3 done" bar used in the verification screens. */
export function StepProgress({ done, total, light }: { done: number; total: number; light?: boolean }) {
  return (
    <View style={{ marginTop: 14 }}>
      <View style={[s.track, light && { backgroundColor: withAlpha(colors.primaryFg, 0.25) }]}>
        <View style={[s.fill, { width: `${Math.round((done / Math.max(total, 1)) * 100)}%` as any },
          light && { backgroundColor: colors.primaryFg }]} />
      </View>
      <Text style={[s.progressText, light && { color: colors.primaryFg }]}>{done} of {total} steps done</Text>
    </View>
  );
}

const s = StyleSheet.create({
  chip: { flexDirection: "row", alignItems: "center", gap: 4, paddingHorizontal: 9, paddingVertical: 4, borderRadius: 999 },
  chipText: { fontSize: 11, fontWeight: "800" },
  hero: { borderRadius: 24, padding: 20, overflow: "hidden" },
  orb: { position: "absolute", borderRadius: 999, backgroundColor: "rgba(255,255,255,0.10)" },
  heroIcon: { width: 48, height: 48, borderRadius: 16, alignItems: "center", justifyContent: "center",
    backgroundColor: "rgba(255,255,255,0.18)", borderWidth: 1, borderColor: "rgba(255,255,255,0.28)", marginBottom: 12 },
  heroTitle: { fontSize: 22, fontWeight: "900", color: colors.primaryFg, letterSpacing: -0.4 },
  heroSub: { fontSize: 13.5, color: withAlpha(colors.primaryFg, 0.88), marginTop: 6, lineHeight: 19 },
  card: { backgroundColor: colors.surface, borderRadius: 20, borderWidth: 1, borderColor: colors.border, padding: 16,
    shadowColor: colors.primary, shadowOpacity: 0.06, shadowRadius: 12, shadowOffset: { width: 0, height: 4 }, elevation: 1 },
  row: { flexDirection: "row", alignItems: "center", gap: 12, paddingHorizontal: 14, minHeight: 64, paddingVertical: 10 },
  rowDivider: { borderBottomWidth: StyleSheet.hairlineWidth, borderBottomColor: colors.border },
  tile: { width: 40, height: 40, borderRadius: 12, alignItems: "center", justifyContent: "center" },
  rowTitle: { fontSize: 15, fontWeight: "700", color: colors.textMain },
  rowSub: { fontSize: 12, color: colors.textMuted, marginTop: 2 },
  btn: { minHeight: 50, borderRadius: 14, flexDirection: "row", gap: 8, alignItems: "center", justifyContent: "center", paddingHorizontal: 16 },
  btnOutline: { borderWidth: 1.5, borderColor: colors.primary, backgroundColor: colors.surface },
  btnText: { fontSize: 15, fontWeight: "800" },
  track: { height: 6, borderRadius: 3, backgroundColor: colors.brand100, overflow: "hidden" },
  fill: { height: 6, borderRadius: 3, backgroundColor: colors.primary },
  progressText: { fontSize: 12, fontWeight: "700", color: colors.textMuted, marginTop: 6 },
});
