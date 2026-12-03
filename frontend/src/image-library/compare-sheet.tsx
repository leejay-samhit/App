/** Image library → comparison + decision sheet (approve / reject / replacement). */
import React, { useCallback, useEffect, useState } from "react";
import { ActivityIndicator, Modal, ScrollView, StyleSheet, Text, TextInput, TouchableOpacity, View } from "react-native";
import { SafeAreaView } from "react-native-safe-area-context";
import { Feather } from "@expo/vector-icons";
import { api, formatApiError } from "../api";
import { colors, spacing } from "../theme";
import { notify } from "../notify";
import { ProductImage } from "../product-image";
import { fmtBytes, LibImage, plural, StatusPill, ui } from "./ui";

type Detail = { image: LibImage & { sha256?: string; original_sha256s?: string[] }; references: { count: number; vendor_count: number; products: any[] };
  alternatives: LibImage[]; source_urls: { source_url: string; seen?: number }[]; history: any[]; file_exists: boolean };

function Facts({ img, refs }: { img: LibImage; refs?: { count: number; vendor_count: number } }) {
  return (
    <Text style={ui.body}>
      {img.width}×{img.height}px · {fmtBytes(img.stored_bytes)}{img.compressed ? ` (original ${fmtBytes(img.original_bytes)})` : ""}
      {refs ? ` · ${plural(refs.count, "product", "products")} · ${plural(refs.vendor_count, "vendor", "vendors")}` : img.references != null ? ` · ${plural(img.references, "product", "products")} · ${plural(img.vendor_count || 0, "vendor", "vendors")}` : ""}
    </Text>
  );
}

export function CompareSheet({ id, onClose, onChanged }: { id: string | null; onClose: () => void; onChanged: () => void }) {
  const [d, setD] = useState<Detail | null>(null);
  const [mode, setMode] = useState<"" | "reject" | "replace">("");
  const [reason, setReason] = useState("");
  const [pick, setPick] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [done, setDone] = useState("");
  const [tech, setTech] = useState(false);

  const load = useCallback(async () => {
    if (!id) return;
    setD(null); setMode(""); setReason(""); setPick(null); setDone(""); setTech(false);
    try { setD((await api.get(`/admin/image-library/items/${id}`)).data); }
    catch (e) { notify("Couldn't open photo", formatApiError(e)); onClose(); }
  }, [id, onClose]);
  useEffect(() => { load(); }, [id]); // eslint-disable-line react-hooks/exhaustive-deps -- onClose is a new fn each parent render; reloading on it wiped the result banner

  const act = async (path: string, body: any, okMsg: (r: any) => string) => {
    setBusy(true);
    try { const { data } = await api.post(`/admin/image-library/items/${id}/${path}`, body); onChanged(); await load(); setDone(okMsg(data)); }
    catch (e) { notify("Not done", formatApiError(e)); } finally { setBusy(false); }
  };

  const confirmReject = () => {
    if (!d) return;
    const alt = d.alternatives.find((a) => a.id === pick);
    const n = d.references.count;
    const msg = alt
      ? `${n} ${n === 1 ? "product" : "products"} will switch to the photo you picked (used by ${plural(alt.references, "product", "products")} · ${plural(alt.vendor_count, "vendor", "vendors")}).`
      : `The photo will be removed from ${n} ${n === 1 ? "product" : "products"} and ${n === 1 ? "it is" : "they are"} marked as needing a new photo.`;
    notify("Reject this photo?", `${msg}\n\nThe file itself is deleted only if nothing else uses it; shared or older files are kept.`, [
      { text: "Cancel", style: "cancel" },
      { text: "Reject", style: "destructive", onPress: () => act("reject", { reason, replacement_image_id: pick || undefined, confirm: true }, (r) =>
        `Rejected · ${plural(r.products_updated, "product", "products")} updated${r.replacement ? " to the chosen photo" : ""}${r.products_needing_replacement ? ` · ${plural(r.products_needing_replacement, "product needs", "products need")} a new photo` : ""} · ${r.file_deleted ? "file deleted from storage" : `file kept (${r.kept_reason})`}`) },
    ]);
  };

  const img = d?.image;
  const open = img && img.status !== "rejected";
  return (
    <Modal visible={!!id} animationType="slide" onRequestClose={onClose}>
      <SafeAreaView style={{ flex: 1, backgroundColor: colors.bg }} edges={["top", "bottom"]}>
        <View style={st.header}>
          <TouchableOpacity onPress={onClose} style={st.iconBtn} testID="cmp-close" accessibilityLabel="Close"><Feather name="x" size={22} color={colors.textMain} /></TouchableOpacity>
          <Text style={st.title}>Compare photo</Text>
          {img ? <View style={{ alignSelf: "center" }}><StatusPill status={img.status} /></View> : null}
        </View>
        {!d || !img ? <ActivityIndicator color={colors.primary} style={{ marginTop: 40 }} /> : (
          <ScrollView contentContainerStyle={{ padding: spacing.md, paddingBottom: 60 }} keyboardShouldPersistTaps="handled">
            {done ? <View style={[ui.card, { borderColor: colors.success }]} testID="cmp-result"><Text style={ui.strong}>{done}</Text></View> : null}
            <Text style={st.section}>THIS PHOTO</Text>
            <View style={ui.card}>
              <ProductImage uri={img.ref} style={st.hero} resizeMode="contain" />
              <Text style={[ui.strong, { marginTop: 8 }]}>{d.references.products[0]?.name || "Not used by any product yet"}</Text>
              <Text style={ui.body}>{d.references.products[0]?.category || "—"}</Text>
              <Facts img={img} refs={d.references} />
              {img.rejected_reason ? <Text style={[ui.body, { color: colors.error }]}>Rejected: {img.rejected_reason}{img.file_deleted ? " · file deleted" : img.kept_reason ? ` · file kept: ${img.kept_reason}` : ""}</Text> : null}
            </View>

            {open && mode === "" ? (
              <View style={{ gap: 8, marginBottom: 16 }}>
                {img.status !== "approved" ? (
                <TouchableOpacity disabled={busy} onPress={() => act("approve", {}, () => "Approved — this photo stays on its products.")} style={[ui.btn, { backgroundColor: colors.success }]} testID="cmp-approve">
                  <Feather name="check" size={16} color="#fff" /><Text style={ui.btnText}>Approve this photo</Text>
                </TouchableOpacity>
                ) : null}
                <TouchableOpacity disabled={busy} onPress={() => setMode("reject")} style={[ui.btnGhost, { borderColor: colors.error }]} testID="cmp-reject">
                  <Feather name="x" size={16} color={colors.error} /><Text style={[ui.btnGhostText, { color: colors.error }]}>Reject or use an existing photo</Text>
                </TouchableOpacity>
                <TouchableOpacity disabled={busy} onPress={() => setMode("replace")} style={ui.btnGhost} testID="cmp-replace">
                  <Feather name="refresh-cw" size={16} color={colors.textMain} /><Text style={ui.btnGhostText}>Ask the vendor for a new photo</Text>
                </TouchableOpacity>
              </View>
            ) : null}
            {open && mode ? (
              <View style={ui.card}>
                <Text style={ui.h2}>{mode === "reject" ? "Reject this photo" : "Request a replacement"}</Text>
                <Text style={ui.body}>{mode === "reject" ? "Tap an approved photo below to put it on these products instead, or leave none selected to mark them as needing a new photo." : "The photo stays visible until the vendor uploads a new one; the products are marked as needing a new photo."}</Text>
                <TextInput value={reason} onChangeText={setReason} placeholder="Reason (shown in the history)" placeholderTextColor={colors.textMuted} style={[ui.input, { marginVertical: 8 }]} testID="cmp-reason" />
                <View style={ui.row}>
                  <TouchableOpacity onPress={() => { setMode(""); setPick(null); }} style={[ui.btnGhost, { flex: 1 }]} testID="cmp-cancel"><Text style={ui.btnGhostText}>Cancel</Text></TouchableOpacity>
                  <TouchableOpacity disabled={busy || !reason.trim()} onPress={mode === "reject" ? confirmReject : () => act("request-replacement", { reason }, (r) => `Replacement requested · ${plural(r.products_flagged, "product", "products")} marked`)}
                    style={[ui.btn, { flex: 1, backgroundColor: mode === "reject" ? colors.error : colors.primary }, (busy || !reason.trim()) && ui.dim]} testID="cmp-submit">
                    {busy ? <ActivityIndicator color="#fff" /> : <Text style={ui.btnText}>{mode === "reject" ? (pick ? "Reject & use selected" : "Reject") : "Request"}</Text>}
                  </TouchableOpacity>
                </View>
              </View>
            ) : null}

            <Text style={st.section}>{img.candidates?.length ? "LOOKS LIKE THESE APPROVED PHOTOS" : "APPROVED ALTERNATIVES"}</Text>
            {d.alternatives.length ? d.alternatives.map((a) => (
              <TouchableOpacity key={a.id} disabled={mode !== "reject"} onPress={() => setPick(pick === a.id ? null : a.id)}
                style={[ui.card, st.alt, pick === a.id && { borderColor: colors.primary, borderWidth: 2 }]} testID={`cmp-alt-${a.id}`}>
                <ProductImage uri={a.ref} style={st.altImg} resizeMode="cover" compact />
                <View style={{ flex: 1, gap: 2 }}>
                  {a.similarity != null ? <Text style={st.sim}>{a.similarity}% alike</Text> : <Text style={ui.body}>{a.reason}</Text>}
                  {a.relation ? <Text style={ui.body}>{a.relation === "same_photo" ? "Same photo, other size — check the product" : "Possible variant — check the product"}</Text> : null}
                  <Text style={ui.strong} numberOfLines={1}>{a.product?.name || "—"}</Text>
                  <Text style={ui.body} numberOfLines={1}>{a.product?.category || ""}</Text>
                  <Facts img={a} />
                </View>
                {mode === "reject" ? <Feather name={pick === a.id ? "check-circle" : "circle"} size={20} color={pick === a.id ? colors.primary : colors.textMuted} /> : null}
              </TouchableOpacity>
            )) : <View style={ui.card}><Text style={ui.body}>No approved photo of this product exists yet.</Text></View>}

            <TouchableOpacity onPress={() => setTech(!tech)} style={[ui.row, { marginTop: 16, minHeight: 44 }]} testID="cmp-tech">
              <Feather name={tech ? "chevron-down" : "chevron-right"} size={16} color={colors.textMuted} /><Text style={ui.body}>Technical details & history</Text>
            </TouchableOpacity>
            {tech ? (
              <View style={ui.card}>
                <Text style={ui.mono} selectable>Image ID: {img.id}{"\n"}File: {img.ref}{"\n"}SHA-256: {img.sha256}{"\n"}Type: {img.content_type} · origin {img.origin} · {img.scope}</Text>
                {d.source_urls.map((u) => <Text key={u.source_url} style={ui.mono} selectable numberOfLines={2}>• {u.source_url} (seen {u.seen || 1}×)</Text>)}
                {d.history.map((h, i) => <Text key={i} style={ui.mono}>{new Date(h.at * 1000).toLocaleString()} · {h.event}{h.actor_email ? ` · ${h.actor_email}` : ""}{h.details?.reason ? ` · ${h.details.reason}` : ""}</Text>)}
              </View>
            ) : null}
          </ScrollView>
        )}
      </SafeAreaView>
    </Modal>
  );
}

const st = StyleSheet.create({
  header: { flexDirection: "row", alignItems: "center", gap: 8, paddingHorizontal: spacing.md, paddingVertical: 8, minHeight: 60 },
  iconBtn: { width: 44, height: 44, alignItems: "center", justifyContent: "center" },
  title: { flex: 1, fontSize: 18, fontWeight: "800", color: colors.textMain },
  section: { fontSize: 11, fontWeight: "900", letterSpacing: 1, color: colors.textMuted, marginBottom: 6, marginTop: 4 },
  hero: { width: "100%", aspectRatio: 1, maxHeight: 420, alignSelf: "center", borderRadius: 12, backgroundColor: colors.surfaceMuted },
  alt: { flexDirection: "row", alignItems: "center", gap: 10 },
  altImg: { width: 84, height: 84, borderRadius: 10 },
  sim: { fontSize: 15, fontWeight: "900", color: "#B26A00" },
});
