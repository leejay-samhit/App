/**
 * Shared supplier-format detail card (Nov 2026): versions, mapping, test
 * report and history. Actions are passed in by the vendor / admin screen.
 */
import React from "react";
import { View, Text } from "react-native";
import { sfStyles as s, fieldLabel } from "./supplier-format-editor";
import { colors } from "./theme";

export const SF_STATUS: Record<string, string> = {
  draft: "Draft", testing: "Tested", pending_approval: "Pending approval", approved: "Approved", superseded: "Previous version",
  rejected: "Rejected", changes_requested: "Changes requested", withdrawn: "Withdrawn", suspended: "Suspended", disabled: "Disabled",
};

export function VersionCard({ v, active, children }: { v: any; active: boolean; children?: React.ReactNode }) {
  const rep = v.test_report;
  return (
    <View style={[s.card, active && { borderColor: colors.primary }]} testID={`sf-version-${v.version}`}>
      <Text style={s.title}>Version {v.version} · {SF_STATUS[v.status] || v.status}{active ? " · in use" : ""}</Text>
      <Text style={s.body}>{String(v.file_type).toUpperCase()} · sample {v.sample_filename}{v.items_path ? ` · records under "${v.items_path}"` : ""}</Text>
      {v.decision_reason ? <Text style={[s.body, { color: "#B3261E" }]}>Admin: {v.decision_reason}</Text> : null}
      <Text style={s.section}>MAPPING</Text>
      {Object.entries<string>(v.mapping || {}).map(([k, src]) => (
        <Text key={k} style={s.body}>{fieldLabel(k)}{(v.mandatory || []).includes(k) ? " *" : ""} ← {src}</Text>
      ))}
      {rep ? (
        <>
          <Text style={s.section}>TEST RESULT</Text>
          <Text style={[s.body, { color: rep.passed ? colors.textMain : "#B3261E", fontWeight: "700" }]}>
            {rep.passed ? "Passed" : "Failed"} · {rep.valid_rows}/{rep.tested_rows} rows valid · detected as this format: {rep.detected_as_self ? "yes" : "no"}
            {rep.conflicts_with?.length ? ` · clashes with ${rep.conflicts_with.join(", ")}` : ""}
          </Text>
          {(rep.row_errors || []).slice(0, 6).map((e: any) => <Text key={e.row} style={s.body}>• Row {e.row}: {e.errors.join("; ")}</Text>)}
        </>
      ) : null}
      {(v.history || []).length ? <Text style={s.section}>HISTORY</Text> : null}
      {(v.history || []).slice(-8).map((h: any, i: number) => (
        <Text key={i} style={[s.body, { fontSize: 11.5 }]}>{new Date(h.at).toLocaleString()} · {h.event}{h.reason ? ` · ${h.reason}` : ""}</Text>
      ))}
      {children}
    </View>
  );
}
