// Vendor · Request Edit — Nov 2026
//
// Approved vendors cannot edit their profile directly. This screen lets
// them submit a change request that admins review before applying it to
// their live profile.
import React, { useCallback, useEffect, useState } from "react";
import {
  View,
  Text,
  StyleSheet,
  ScrollView,
  TextInput,
  TouchableOpacity,
  ActivityIndicator,
  KeyboardAvoidingView,
  Platform,
} from "react-native";
import { SafeAreaView } from "react-native-safe-area-context";
import { Feather } from "@expo/vector-icons";
import { useRouter } from "expo-router";
import { api, formatApiError } from "../../src/api";
import { colors, radii, spacing } from "../../src/theme";
import { LocationPicker, LocationValue } from "../../src/LocationPicker";
import { useSecureScreen } from "../../src/use-secure-screen";
import { notify } from "../../src/notify";

type MyStatus = { user?: any; application?: any };

export default function VendorRequestEdit() {
  useSecureScreen();
  const router = useRouter();
  const [loading, setLoading] = useState(true);
  const [submitting, setSubmitting] = useState(false);
  const [status, setStatus] = useState<MyStatus | null>(null);
  // Editable fields — pre-filled with current vendor profile
  const [shopName, setShopName] = useState("");
  const [description, setDescription] = useState("");
  const [phone, setPhone] = useState("");
  const [gst, setGst] = useState("");
  const [pan, setPan] = useState("");
  const [bankName, setBankName] = useState("");
  const [bankAccount, setBankAccount] = useState("");
  const [bankIfsc, setBankIfsc] = useState("");
  const [note, setNote] = useState("");
  const [shopLocation, setShopLocation] = useState<LocationValue>({
    latitude: null, longitude: null, pincode: "", state: "",
    district: "", city: "", address: "",
  });
  const [deliveryRadiusKm, setDeliveryRadiusKm] = useState<number | null>(null);
  // Jun 2026 — "Everyone" zone. Vendor asks admin for permission to ship
  // anywhere in India; once approved every customer sees the shop's
  // published products regardless of pincode (far-away orders are
  // online / wallet payment only — no cash to collect).
  const [deliverEverywhere, setDeliverEverywhere] = useState<boolean>(false);
  // Nov 2026 — Union model.  Vendor can enable a km-radius, an
  // "entire pincode" catch-all, and extra pincodes — all together.
  const [coverEntirePincode, setCoverEntirePincode] = useState<boolean>(false);
  // Nov 2026 — Multi-pincode delivery zone.  Vendor can tag any number
  // of pincodes they explicitly deliver to (union with the km-radius).
  const [deliveryPincodes, setDeliveryPincodes] = useState<string[]>([]);
  const [pincodeInput, setPincodeInput] = useState("");
  const [pendingReq, setPendingReq] = useState<any>(null);
  // Jun 2026 (Phase 5A) — what the delivery engine says is LIVE right now,
  // plus a tester so the vendor can confirm a pincode really is covered
  // instead of guessing whether their radius edit went through.
  const [zone, setZone] = useState<any>(null);
  const [testPin, setTestPin] = useState("");
  const [testing, setTesting] = useState(false);
  const [testResult, setTestResult] = useState<string>("");

  const loadZone = useCallback(async () => {
    try {
      const r = await api.get<any>("/vendor/me/delivery-zone");
      setZone(r.data);
    } catch { /* non-fatal */ }
  }, []);

  const runZoneTest = useCallback(async () => {
    if (testPin.length !== 6) return;
    setTesting(true); setTestResult("");
    try {
      const r = await api.get<any>("/vendor/me/delivery-zone/check", { params: { pincode: testPin } });
      const d = r.data || {};
      const why =
        d.reason === "everywhere" ? "you deliver to everyone in India"
        : d.reason === "pincode" ? "matches your pincode list"
        : d.reason === "radius" || d.reason === "radius_pincode_centre" ? `inside your ${zone?.radius_km ?? ""} km radius (${d.distance_km} km away)`
        : d.reason === "delivery_off" ? "your delivery is switched off"
        : "outside your delivery zone";
      setTestResult(`${d.covered ? "✅ You deliver to" : "❌ You don't deliver to"} ${testPin} — ${why}.`);
    } catch (e) {
      setTestResult(`Couldn't check: ${formatApiError(e)}`);
    } finally { setTesting(false); }
  }, [testPin, zone]);

  useEffect(() => {
    (async () => {
      try {
        const r = await api.get<MyStatus>("/vendor/me/status");
        setStatus(r.data);
        const u = (r.data?.user || {}) as any;
        const a = (r.data?.application || {}) as any;
        setShopName(u.shop_name || a.shop_name || "");
        setDescription(a.description || "");
        setPhone(u.phone || "");
        setGst(u.gst_number || a.gst_number || "");
        setPan(u.pan_number || a.pan_number || "");
        setBankName(u.bank_name || a.bank_name || "");
        setBankAccount(u.bank_account || a.bank_account || "");
        setBankIfsc(u.bank_ifsc || a.bank_ifsc || "");
        setShopLocation({
          latitude: (u.location?.coordinates?.[1]) ?? null,
          longitude: (u.location?.coordinates?.[0]) ?? null,
          pincode: u.pincode || a.pincode || "",
          state: u.state || a.state || "",
          district: u.district || a.district || "",
          city: u.city || a.city || "",
          address: u.store_address || a.store_address || "",
        });
        const km = u.delivery_radius_km ?? a.delivery_radius_km;
        setDeliveryRadiusKm(typeof km === "number" && km > 0 ? km : null);
        // Legacy "delivery_radius_mode=pincode" == "cover entire pincode" ON.
        const mode = u.delivery_radius_mode ?? a.delivery_radius_mode ?? "pincode";
        setDeliverEverywhere(mode === "everywhere");
        setCoverEntirePincode(mode === "pincode" || mode === "both");
        const pins = u.delivery_pincodes ?? a.delivery_pincodes ?? [];
        setDeliveryPincodes(Array.isArray(pins) ? pins.map(String) : []);
        // Check for existing pending request
        try {
          const mine = await api.get<{ items: any[] }>("/vendor/edit-requests/mine");
          const pending = (mine.data?.items || []).find((x: any) => x.status === "pending");
          setPendingReq(pending || null);
        } catch { /* ignore */ }
      } catch (e) {
        notify("Failed to load", formatApiError(e));
      } finally {
        setLoading(false);
      }
    })();
    loadZone();
  }, [loadZone]);

  const onSubmit = async () => {
    if (pendingReq) {
      notify("Pending request", "You already have a pending edit request. Wait for admin review before submitting another.");
      return;
    }
    setSubmitting(true);
    try {
      const body: Record<string, any> = {
        shop_name: shopName.trim() || undefined,
        description: description.trim() || undefined,
        phone: phone.trim() || undefined,
        gst_number: gst.trim() || undefined,
        pan_number: pan.trim() || undefined,
        bank_name: bankName.trim() || undefined,
        bank_account: bankAccount.trim() || undefined,
        bank_ifsc: bankIfsc.trim() || undefined,
        pincode: shopLocation.pincode || undefined,
        state: shopLocation.state || undefined,
        district: shopLocation.district || undefined,
        city: shopLocation.city || undefined,
        store_address: shopLocation.address || undefined,
        delivery_radius_km: deliveryRadiusKm ?? null,
        // Nov 2026 — Radius mode encodes BOTH toggles:
        //   "both"    = km-radius + entire-pincode both on
        //   "radius"  = only km-radius
        //   "pincode" = only entire-pincode
        //   "none"    = neither (only explicit extra pincodes)
        delivery_radius_mode: (() => {
          const hasKm = typeof deliveryRadiusKm === "number" && deliveryRadiusKm > 0;
          if (deliverEverywhere) return "everywhere";
          if (hasKm && coverEntirePincode) return "both";
          if (hasKm) return "radius";
          if (coverEntirePincode) return "pincode";
          return "none";
        })(),
        delivery_pincodes: deliveryPincodes,
        location: (shopLocation.latitude !== null && shopLocation.longitude !== null)
          ? { type: "Point", coordinates: [shopLocation.longitude, shopLocation.latitude] }
          : undefined,
        note: note.trim() || undefined,
      };
      await api.post("/vendor/edit-requests", body);
      notify(
        "Edit request submitted",
        "Admin will review your changes. You'll see the update once approved.",
        [{ text: "OK", onPress: () => router.back() }],
      );
    } catch (e) { notify("Couldn't submit", formatApiError(e)); }
    finally { setSubmitting(false); }
  };

  if (loading) {
    return (
      <SafeAreaView style={styles.safe} edges={["top"]}>
        <View style={styles.center}><ActivityIndicator size="large" color={colors.primary} /></View>
      </SafeAreaView>
    );
  }

  return (
    <SafeAreaView style={styles.safe} edges={["top"]}>
      <KeyboardAvoidingView style={{ flex: 1 }} behavior={Platform.OS === "ios" ? "padding" : "height"}>
        <View style={styles.header}>
          <TouchableOpacity onPress={() => router.back()} style={styles.iconBtn}><Feather name="arrow-left" size={20} color={colors.textMain} /></TouchableOpacity>
          <Text style={styles.title}>Request Vendor Edit</Text>
          <View style={{ width: 40 }} />
        </View>
        <ScrollView contentContainerStyle={{ padding: spacing.screen, paddingBottom: 80 }} keyboardShouldPersistTaps="handled">
          {pendingReq ? (
            <View style={[styles.card, { backgroundColor: "#FFF4E5" }]}>
              <Feather name="clock" size={22} color="#7A4A0E" />
              <View style={{ flex: 1, marginLeft: 10 }}>
                <Text style={styles.cardTitle}>Pending request</Text>
                <Text style={styles.cardBody}>You submitted an edit request on {new Date(pendingReq.created_at).toLocaleDateString()}. Wait for admin to review it before submitting a new one.</Text>
              </View>
            </View>
          ) : (
            <View style={[styles.card, { backgroundColor: "#E6F1FB" }]}>
              <Feather name="info" size={22} color="#1F5E9E" />
              <View style={{ flex: 1, marginLeft: 10 }}>
                <Text style={styles.cardTitle}>Changes require admin approval</Text>
                <Text style={styles.cardBody}>Only fill the fields you want to change. Admin will apply approved changes to your live profile.</Text>
              </View>
            </View>
          )}

          {/* Jun 2026 (Phase 5A) — what's LIVE right now, straight from the
              same engine the customer shop uses, plus a coverage tester. */}
          {zone ? (
            <View style={styles.zoneCard} testID="vendor-live-zone">
              <View style={styles.zoneHead}>
                <Feather name="map-pin" size={16} color={colors.primary} />
                <Text style={styles.zoneTitle}>My live delivery zone</Text>
              </View>
              <Text style={styles.zoneLine}>
                {zone.explains?.everywhere ? "• Everyone — all of India\n" : ""}
                {zone.explains?.radius ? `• ${zone.radius_km} km around the shop\n` : ""}
                {zone.explains?.pincode ? `• All of pincode ${zone.store_pincode}\n` : ""}
                {zone.explains?.extra_pincodes ? `• Extra pincodes: ${(zone.pincodes || []).join(", ")}\n` : ""}
                {!zone.explains?.everywhere && !zone.explains?.radius && !zone.explains?.pincode && !zone.explains?.extra_pincodes
                  ? "• Nothing set — customers can't see your products yet."
                  : ""}
              </Text>
              {!zone.has_coordinates ? (
                <Text style={styles.zoneWarn}>Shop coordinates missing — the km radius can&apos;t be used until you set the location below.</Text>
              ) : null}
              <View style={{ flexDirection: "row", gap: 6, marginTop: 8 }}>
                <TextInput
                  value={testPin}
                  onChangeText={(v) => { setTestPin(v.replace(/\D/g, "").slice(0, 6)); setTestResult(""); }}
                  placeholder="Check a pincode"
                  placeholderTextColor={colors.textMuted}
                  keyboardType="number-pad"
                  style={[styles.input, { flex: 1, marginTop: 0 }]}
                  testID="vendor-zone-test-input"
                />
                <TouchableOpacity
                  onPress={runZoneTest}
                  disabled={testPin.length !== 6 || testing}
                  style={[styles.zoneTestBtn, (testPin.length !== 6 || testing) && { opacity: 0.5 }]}
                  testID="vendor-zone-test-btn"
                >
                  {testing ? <ActivityIndicator color={colors.primaryFg} size="small" /> : <Text style={styles.zoneTestBtnText}>Check</Text>}
                </TouchableOpacity>
              </View>
              {testResult ? <Text style={styles.zoneResult} testID="vendor-zone-test-result">{testResult}</Text> : null}
            </View>
          ) : null}

          <Text style={styles.section}>SHOP DETAILS</Text>
          <Text style={styles.label}>Shop name</Text>
          <TextInput style={styles.input} value={shopName} onChangeText={setShopName} placeholderTextColor={colors.textMuted} editable={!pendingReq} />
          <Text style={styles.label}>Description</Text>
          <TextInput style={[styles.input, styles.area]} value={description} onChangeText={setDescription} multiline textAlignVertical="top" placeholderTextColor={colors.textMuted} editable={!pendingReq} />
          <Text style={styles.label}>Phone</Text>
          <TextInput style={styles.input} value={phone} onChangeText={setPhone} keyboardType="phone-pad" placeholderTextColor={colors.textMuted} editable={!pendingReq} />

          <Text style={styles.section}>DOCUMENTS</Text>
          <Text style={styles.label}>GST number</Text>
          <TextInput style={styles.input} value={gst} onChangeText={setGst} autoCapitalize="characters" placeholderTextColor={colors.textMuted} editable={!pendingReq} />
          <Text style={styles.label}>PAN number</Text>
          <TextInput style={styles.input} value={pan} onChangeText={setPan} autoCapitalize="characters" placeholderTextColor={colors.textMuted} editable={!pendingReq} />

          <Text style={styles.section}>PAYOUT BANK ACCOUNT</Text>
          <Text style={styles.label}>Bank name</Text>
          <TextInput style={styles.input} value={bankName} onChangeText={setBankName} placeholderTextColor={colors.textMuted} editable={!pendingReq} />
          <Text style={styles.label}>Account number</Text>
          <TextInput style={styles.input} value={bankAccount} onChangeText={setBankAccount} keyboardType="number-pad" placeholderTextColor={colors.textMuted} editable={!pendingReq} />
          <Text style={styles.label}>IFSC code</Text>
          <TextInput style={styles.input} value={bankIfsc} onChangeText={setBankIfsc} autoCapitalize="characters" placeholderTextColor={colors.textMuted} editable={!pendingReq} />

          <LocationPicker
            value={shopLocation}
            onChange={setShopLocation}
            title="Shop location"
            hint="Tap 'Use current' to auto-fill via GPS, or edit the pincode manually."
            extraSlot={
              <View style={{ gap: 8 }}>
                <Text style={styles.label}>Delivery radius (km)</Text>
                <View style={{ flexDirection: "row", flexWrap: "wrap", gap: 6 }}>
                  {([null, 2, 5, 10, 20, 50] as const).map((r) => {
                    const active = deliveryRadiusKm === r && !deliverEverywhere;
                    const label = r === null ? "None" : `${r} km`;
                    return (
                      <TouchableOpacity key={String(r)} disabled={!!pendingReq} onPress={() => { setDeliverEverywhere(false); setDeliveryRadiusKm(r as any); }} style={[styles.radiusChip, active && styles.radiusChipActive]}>
                        <Text style={[styles.radiusChipText, active && styles.radiusChipTextActive]}>{label}</Text>
                      </TouchableOpacity>
                    );
                  })}
                  {/* Jun 2026 — ship anywhere in India (admin approval). */}
                  <TouchableOpacity
                    disabled={!!pendingReq}
                    onPress={() => setDeliverEverywhere((v) => !v)}
                    style={[styles.radiusChip, deliverEverywhere && styles.radiusChipActive]}
                    testID="vendor-edit-radius-everyone"
                  >
                    <Feather name="globe" size={12} color={deliverEverywhere ? colors.primaryFg : colors.textMain} />
                    <Text style={[styles.radiusChipText, deliverEverywhere && styles.radiusChipTextActive, { marginLeft: 5 }]}>Everyone</Text>
                  </TouchableOpacity>
                </View>
                {deliverEverywhere ? (
                  <Text style={{ fontSize: 11, lineHeight: 16, color: colors.textMuted }} testID="vendor-edit-everyone-note">
                    Everyone: once admin approves, customers anywhere in India see your published products.
                    Orders from outside your own pincode / km radius must be paid online or by wallet (no cash on delivery).
                  </Text>
                ) : null}

                {/* Nov 2026 — "Also cover entire shop pincode" checkbox.
                    Independent of the km-radius above so vendors can
                    have BOTH turned on (union — any match delivers). */}
                <TouchableOpacity
                  disabled={!!pendingReq}
                  onPress={() => setCoverEntirePincode((v) => !v)}
                  activeOpacity={0.75}
                  style={{
                    flexDirection: "row", alignItems: "center", gap: 10,
                    padding: 12, marginTop: 8,
                    borderRadius: 12, borderWidth: 1,
                    borderColor: coverEntirePincode ? colors.primary : colors.border,
                    backgroundColor: coverEntirePincode ? colors.brand100 : colors.surface,
                  }}
                  testID="vendor-edit-cover-entire-pincode"
                >
                  <View style={{
                    width: 22, height: 22, borderRadius: 6,
                    borderWidth: 2,
                    borderColor: coverEntirePincode ? colors.primary : colors.border,
                    backgroundColor: coverEntirePincode ? colors.primary : "transparent",
                    alignItems: "center", justifyContent: "center",
                  }}>
                    {coverEntirePincode ? <Feather name="check" size={14} color="#fff" /> : null}
                  </View>
                  <View style={{ flex: 1, minWidth: 0 }}>
                    <Text style={{ fontSize: 13, fontWeight: "800", color: colors.textMain }}>
                      Also cover entire shop pincode
                    </Text>
                    <Text style={{ fontSize: 11, color: colors.textMuted, marginTop: 2 }}>
                      Any address in your shop&apos;s pincode is deliverable, even beyond the km radius.
                    </Text>
                  </View>
                </TouchableOpacity>

                {/* ── Nov 2026 — Extra delivery pincodes ─────────
                    Vendor can tag pincodes they explicitly deliver to.
                    These are added on top of the km-radius (union). */}
                <View style={{ marginTop: 4 }}>
                  <Text style={styles.label}>Extra delivery pincodes (optional)</Text>
                  <Text style={{ fontSize: 11, color: colors.textMuted, marginBottom: 4 }}>
                    Tag pincodes beyond the km radius. Customers in these pincodes will see your products.
                  </Text>
                  <View style={{ flexDirection: "row", gap: 6 }}>
                    <TextInput
                      value={pincodeInput}
                      onChangeText={(v) => setPincodeInput(v.replace(/\D/g, "").slice(0, 6))}
                      placeholder="e.g. 517644"
                      placeholderTextColor={colors.textMuted}
                      style={[styles.input, { flex: 1, marginTop: 0 }]}
                      keyboardType="number-pad"
                      returnKeyType="done"
                      editable={!pendingReq}
                      onSubmitEditing={() => {
                        const v = pincodeInput.trim();
                        if (v.length !== 6) return;
                        if (deliveryPincodes.includes(v)) { setPincodeInput(""); return; }
                        setDeliveryPincodes([...deliveryPincodes, v]);
                        setPincodeInput("");
                      }}
                      testID="vendor-edit-pincode-input"
                    />
                    <TouchableOpacity
                      disabled={!!pendingReq || pincodeInput.length !== 6}
                      onPress={() => {
                        const v = pincodeInput.trim();
                        if (v.length !== 6) return;
                        if (deliveryPincodes.includes(v)) { setPincodeInput(""); return; }
                        setDeliveryPincodes([...deliveryPincodes, v]);
                        setPincodeInput("");
                      }}
                      style={[styles.addPinBtn, (pincodeInput.length !== 6 || !!pendingReq) && { opacity: 0.4 }]}
                      testID="vendor-edit-pincode-add"
                    >
                      <Feather name="plus" size={18} color={colors.primaryFg} />
                    </TouchableOpacity>
                  </View>
                  {deliveryPincodes.length > 0 ? (
                    <View style={{ flexDirection: "row", flexWrap: "wrap", gap: 6, marginTop: 8 }}>
                      {deliveryPincodes.map((p) => (
                        <View key={p} style={styles.pinChip}>
                          <Feather name="map-pin" size={11} color={colors.primary} />
                          <Text style={styles.pinChipText}>{p}</Text>
                          {!pendingReq ? (
                            <TouchableOpacity
                              onPress={() => setDeliveryPincodes(deliveryPincodes.filter((x) => x !== p))}
                              hitSlop={{ top: 6, bottom: 6, left: 6, right: 6 }}
                              testID={`vendor-edit-pincode-remove-${p}`}
                            >
                              <Feather name="x" size={11} color={colors.textMuted} />
                            </TouchableOpacity>
                          ) : null}
                        </View>
                      ))}
                    </View>
                  ) : null}
                </View>
              </View>
            }
          />

          <Text style={styles.label}>Reason / note for admin (optional)</Text>
          <TextInput style={[styles.input, styles.area]} value={note} onChangeText={setNote} multiline textAlignVertical="top" placeholder="Briefly explain the reason — helps admin approve faster." placeholderTextColor={colors.textMuted} editable={!pendingReq} />

          <TouchableOpacity
            onPress={onSubmit}
            disabled={submitting || !!pendingReq}
            style={[styles.primaryBtn, (submitting || pendingReq) && { opacity: 0.55 }]}
            testID="vendor-edit-submit"
          >
            {submitting ? <ActivityIndicator color={colors.primaryFg} /> : (
              <>
                <Feather name="send" size={16} color={colors.primaryFg} />
                <Text style={styles.primaryBtnText}>  Submit for approval</Text>
              </>
            )}
          </TouchableOpacity>
          <Text style={styles.note}>Only fields where you changed the value will be sent to admin.</Text>
        </ScrollView>
      </KeyboardAvoidingView>
    </SafeAreaView>
  );
}

const styles = StyleSheet.create({
  safe: { flex: 1, backgroundColor: colors.background },
  center: { flex: 1, alignItems: "center", justifyContent: "center" },
  header: { flexDirection: "row", alignItems: "center", justifyContent: "space-between", paddingHorizontal: spacing.screen, paddingVertical: 12, borderBottomWidth: 1, borderBottomColor: colors.border },
  iconBtn: { width: 40, height: 40, borderRadius: 20, alignItems: "center", justifyContent: "center" },
  title: { fontSize: 18, fontWeight: "800", color: colors.textMain },
  card: { flexDirection: "row", alignItems: "center", borderRadius: radii.card, padding: 14, marginBottom: 16 },
  cardTitle: { fontSize: 14, fontWeight: "800", color: colors.textMain },
  cardBody: { fontSize: 12, color: colors.textMuted, marginTop: 3 },
  section: { fontSize: 11, letterSpacing: 1.5, color: colors.textMuted, fontWeight: "800", marginTop: 16, marginBottom: 8 },
  label: { fontSize: 12, color: colors.textMuted, marginTop: 12, marginBottom: 6, fontWeight: "600" },
  input: { backgroundColor: colors.surface, borderWidth: 1, borderColor: colors.border, borderRadius: radii.input, paddingHorizontal: 16, paddingVertical: 14, fontSize: 14, color: colors.textMain },
  area: { minHeight: 90, paddingTop: 14 },
  primaryBtn: { flexDirection: "row", alignItems: "center", justifyContent: "center", backgroundColor: colors.primary, borderRadius: radii.button, paddingVertical: 15, marginTop: 24 },
  primaryBtnText: { color: colors.primaryFg, fontWeight: "800", fontSize: 14 },
  note: { fontSize: 11, color: colors.textMuted, textAlign: "center", marginTop: 12 },
  // Phase 5A — live delivery-zone card + pincode tester.
  zoneCard: { backgroundColor: colors.surface, borderRadius: radii.card, borderWidth: 1, borderColor: colors.border, padding: 12, marginBottom: 12 },
  zoneHead: { flexDirection: "row", alignItems: "center", gap: 8, marginBottom: 6 },
  zoneTitle: { fontSize: 14, fontWeight: "800", color: colors.textMain },
  zoneLine: { fontSize: 12.5, color: colors.textMain, lineHeight: 19 },
  zoneWarn: { fontSize: 11.5, color: "#B3261E", marginTop: 4, lineHeight: 17 },
  zoneTestBtn: { paddingHorizontal: 16, justifyContent: "center", alignItems: "center", borderRadius: radii.button, backgroundColor: colors.primary, minHeight: 46 },
  zoneTestBtnText: { color: colors.primaryFg, fontWeight: "800", fontSize: 13 },
  zoneResult: { fontSize: 12.5, color: colors.textMain, marginTop: 8, lineHeight: 18 },

  radiusChip: { flexDirection: "row", alignItems: "center", justifyContent: "center", paddingHorizontal: 12, paddingVertical: 8, borderRadius: 999, backgroundColor: colors.surface, borderWidth: 1, borderColor: colors.border },
  radiusChipActive: { backgroundColor: colors.primary, borderColor: colors.primary },
  radiusChipText: { fontSize: 11, fontWeight: "700", color: colors.textMain, letterSpacing: 0.2 },
  radiusChipTextActive: { color: colors.primaryFg },
  addPinBtn: {
    width: 46, height: 46, borderRadius: radii.input,
    backgroundColor: colors.primary,
    alignItems: "center", justifyContent: "center",
  },
  pinChip: {
    flexDirection: "row", alignItems: "center", gap: 5,
    backgroundColor: colors.brand100,
    paddingHorizontal: 10, paddingVertical: 6,
    borderRadius: 999,
    borderWidth: 1, borderColor: colors.primary + "44",
  },
  pinChipText: { fontSize: 12, fontWeight: "800", color: colors.textMain, letterSpacing: 0.5 },
});
