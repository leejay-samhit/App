/** Shared bits for Admin → Image library (Nov 2026). */
import React from "react";
import { StyleSheet, Text, View } from "react-native";
import { colors, radii, spacing } from "../theme";

export type LibImage = {
  id: string; key: string; ref: string; status: string; width: number; height: number;
  stored_bytes: number; original_bytes: number; compressed?: boolean; content_type?: string;
  first_source_url?: string | null; created_at: number; origin?: string; scope?: string;
  references?: number; vendor_count?: number; similarity?: number | null; reason?: string; relation?: string;
  product?: { id: string; name?: string; category?: string } | null;
  candidates?: { image_id: string; ref: string; similarity: number }[];
  rejected_reason?: string; file_deleted?: boolean; kept_reason?: string | null;
};

export const STATUS: Record<string, { label: string; color: string; icon: string }> = {
  pending_review: { label: "Pending review", color: "#B26A00", icon: "clock" },
  approved: { label: "Approved", color: "#1E7D32", icon: "check-circle" },
  rejected: { label: "Rejected", color: "#B3261E", icon: "x-circle" },
  needs_replacement: { label: "Needs replacement", color: "#7B3FA0", icon: "refresh-cw" },
  processing_failed: { label: "Processing failed", color: "#5F6368", icon: "alert-triangle" },
  trashed: { label: "Removed (undo possible)", color: "#5F6368", icon: "trash-2" },
  deleted: { label: "Deleted", color: "#5F6368", icon: "slash" },
};

export function fmtBytes(n?: number): string {
  if (!n) return "0 KB";
  if (n < 1024 * 1024) return `${Math.max(1, Math.round(n / 1024))} KB`;
  if (n < 1024 * 1024 * 1024) return `${(n / 1024 / 1024).toFixed(1)} MB`;
  return `${(n / 1024 / 1024 / 1024).toFixed(2)} GB`;
}

export const num = (n?: number) => (n || 0).toLocaleString("en-IN");

export const plural = (n: number | undefined, one: string, many: string) => `${num(n)} ${n === 1 ? one : many}`;

export function StatusPill({ status }: { status: string }) {
  const s = STATUS[status] || STATUS.approved;
  return (
    <View style={[ui.pill, { borderColor: s.color }]} testID={`status-${status}`}>
      <Text style={[ui.pillText, { color: s.color }]} numberOfLines={1}>{s.label}</Text>
    </View>
  );
}

export const ui = StyleSheet.create({
  card: { backgroundColor: colors.surface, borderRadius: radii.card, borderWidth: 1, borderColor: colors.border, padding: spacing.md, marginBottom: spacing.md },
  h2: { fontSize: 16, fontWeight: "800", color: colors.textMain, marginBottom: 4 },
  body: { fontSize: 13, color: colors.textMuted, lineHeight: 19 },
  strong: { fontSize: 13, color: colors.textMain, fontWeight: "700" },
  mono: { fontSize: 11, color: colors.textMuted, fontFamily: "monospace" },
  pill: { borderWidth: 1, borderRadius: 999, paddingHorizontal: 8, paddingVertical: 2, alignSelf: "flex-start" },
  pillText: { fontSize: 11, fontWeight: "800" },
  row: { flexDirection: "row", alignItems: "center", gap: 8 },
  btn: { minHeight: 44, borderRadius: 999, backgroundColor: colors.primary, alignItems: "center", justifyContent: "center", paddingHorizontal: 16, flexDirection: "row", gap: 6 },
  btnText: { color: "#fff", fontWeight: "800", fontSize: 14 },
  btnGhost: { minHeight: 44, borderRadius: 999, borderWidth: 1, borderColor: colors.border, alignItems: "center", justifyContent: "center", paddingHorizontal: 16, flexDirection: "row", gap: 6 },
  btnGhostText: { color: colors.textMain, fontWeight: "700", fontSize: 14 },
  input: { borderWidth: 1, borderColor: colors.border, borderRadius: radii.input, paddingHorizontal: 12, minHeight: 44, color: colors.textMain, backgroundColor: colors.surface, fontSize: 14 },
  chip: { borderWidth: 1, borderColor: colors.border, borderRadius: 999, paddingHorizontal: 12, minHeight: 44, minWidth: 48, alignItems: "center", justifyContent: "center", marginRight: 8 },
  chipOn: { borderColor: colors.primary, backgroundColor: colors.surfaceMuted },
  chipText: { fontSize: 13, color: colors.textMuted, fontWeight: "700" },
  chipTextOn: { color: colors.primary },
  dim: { opacity: 0.5 },
  empty: { alignItems: "center", paddingVertical: 32, gap: 8 },
});
