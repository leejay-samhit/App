/** Renders the one active Slangcart popup (see src/popup.ts). Mounted once in app/_layout. */
import React, { useEffect, useState } from "react";
import { Modal, Pressable, ScrollView, StyleSheet, Text, TouchableOpacity, View } from "react-native";
import Animated, { useAnimatedStyle, useSharedValue, withSpring, withTiming } from "react-native-reanimated";
import { Feather } from "@expo/vector-icons";
import { colors, radii } from "./theme";
import { closePopup, Popup, PopupButton, PopupKind, subscribePopup } from "./popup";

const INFO = "#6B7280";
const LOOK: Record<PopupKind, { icon: any; tint: string }> = {
  success: { icon: "check", tint: colors.success },
  error: { icon: "x", tint: colors.error },
  warning: { icon: "alert-triangle", tint: colors.warning },
  info: { icon: "info", tint: INFO },
  confirm: { icon: "help-circle", tint: colors.primary },
  network: { icon: "wifi-off", tint: colors.warning },
  auth: { icon: "log-in", tint: colors.primary },
  payment: { icon: "credit-card", tint: colors.primary },
  security: { icon: "shield", tint: colors.primary },
};

function defaultButtons(p: Popup): PopupButton[] {
  if (p.buttons && p.buttons.length) return p.buttons;
  return [{ text: p.kind === "error" || p.kind === "network" ? "Close" : "Got it" }];
}

export function PopupHost() {
  const [p, setP] = useState<Popup | null>(null);
  const scale = useSharedValue(0.92);
  const fade = useSharedValue(0);
  useEffect(() => subscribePopup(setP), []);
  useEffect(() => {
    if (p) { scale.value = 0.92; fade.value = 0; scale.value = withSpring(1, { damping: 16, stiffness: 220 }); fade.value = withTiming(1, { duration: 160 }); }
  }, [p?.id]); // eslint-disable-line react-hooks/exhaustive-deps
  const anim = useAnimatedStyle(() => ({ opacity: fade.value, transform: [{ scale: scale.value }] }));

  if (!p) return null;
  const look = LOOK[p.kind];
  const buttons = defaultButtons(p);
  const cancel = buttons.find((b) => b.style === "cancel");
  const dismissable = p.dismissable ?? (p.kind !== "confirm" || !!cancel);
  // Android back / outside tap = the cancel button (or the only button when there's just one).
  const onDismiss = () => { if (dismissable) closePopup(cancel || (buttons.length === 1 ? buttons[0] : undefined)); };
  const row = buttons.length === 2;

  return (
    <Modal visible transparent animationType="none" onRequestClose={onDismiss} statusBarTranslucent>
      <Pressable style={st.backdrop} onPress={onDismiss} testID="popup-backdrop">
        <Animated.View style={[st.card, anim]}>
          <Pressable onPress={() => {}} style={{ width: "100%", alignItems: "center" }} accessibilityRole="alert"
            accessibilityLabel={`${p.title}. ${p.message || ""}`} testID={p.testID || `popup-${p.kind}`}>
            <View style={[st.badge, { backgroundColor: look.tint + "1A" }]}>
              <Feather name={look.icon} size={24} color={look.tint} />
            </View>
            <Text style={st.title} testID="popup-title">{p.title}</Text>
            {p.message ? (
              <ScrollView style={{ maxHeight: 320, alignSelf: "stretch" }} contentContainerStyle={{ flexGrow: 1 }}>
                <Text style={st.body} testID="popup-message">{p.message}</Text>
              </ScrollView>
            ) : null}
            <View style={[st.btns, row ? st.btnRow : null]}>
              {(row && cancel ? [cancel, ...buttons.filter((b) => b !== cancel)] : buttons).map((b, i, arr) => {
                // Deterministic on every platform: Cancel (if any) first, the last button is the main action.
                const solid = b.style !== "cancel" && i === arr.length - 1;
                const danger = b.style === "destructive";
                return (
                  <TouchableOpacity key={`${b.text}-${i}`} onPress={() => closePopup(b)} accessibilityRole="button"
                    style={[st.btn, row && { flex: 1 }, solid ? { backgroundColor: danger ? colors.error : colors.primary } : st.btnOutline,
                      !solid && danger && { borderColor: colors.error }]}
                    testID={`popup-btn-${i}`}>
                    <Text style={[st.btnText, { color: solid ? "#FFFFFF" : danger ? colors.error : colors.textMain }]} numberOfLines={1}>{b.text}</Text>
                  </TouchableOpacity>
                );
              })}
            </View>
          </Pressable>
        </Animated.View>
      </Pressable>
    </Modal>
  );
}

const st = StyleSheet.create({
  backdrop: { flex: 1, backgroundColor: "rgba(17,24,39,0.55)", alignItems: "center", justifyContent: "center", padding: 24 },
  card: { width: "100%", maxWidth: 380, backgroundColor: colors.surface, borderRadius: Math.max(radii.card, 20), padding: 24, alignItems: "center",
    shadowColor: "#000", shadowOpacity: 0.18, shadowRadius: 24, shadowOffset: { width: 0, height: 10 }, elevation: 12 },
  badge: { width: 56, height: 56, borderRadius: 28, alignItems: "center", justifyContent: "center", marginBottom: 14 },
  title: { fontSize: 19, fontWeight: "800", color: colors.textMain, textAlign: "center" },
  body: { fontSize: 14, color: colors.textMuted, textAlign: "center", marginTop: 8, lineHeight: 21 },
  btns: { alignSelf: "stretch", gap: 10, marginTop: 22 },
  btnRow: { flexDirection: "row" },
  btn: { minHeight: 48, borderRadius: 14, alignItems: "center", justifyContent: "center", paddingHorizontal: 14 },
  btnOutline: { borderWidth: 1, borderColor: colors.border, backgroundColor: colors.surface },
  btnText: { fontSize: 15, fontWeight: "800" },
});
