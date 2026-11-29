/** Vendor dashboard banner: shown only when some of the vendor's products are missing a photo. */
import React, { useCallback, useState } from "react";
import { Text, TouchableOpacity, View } from "react-native";
import { Feather } from "@expo/vector-icons";
import { useFocusEffect, useRouter } from "expo-router";
import { api } from "./api";
import { colors } from "./theme";

export function MissingPhotosBanner() {
  const router = useRouter();
  const [n, setN] = useState(0);
  useFocusEffect(useCallback(() => {
    api.get("/vendor/me/missing-photos").then((r) => setN(r.data.count || 0)).catch(() => setN(0));
  }, []));
  if (!n) return null;
  return (
    <TouchableOpacity onPress={() => router.push("/vendor/missing-photos" as any)} activeOpacity={0.85} testID="vendor-missing-photos-banner"
      style={{ flexDirection: "row", alignItems: "center", gap: 12, padding: 14, marginBottom: 14, borderRadius: 16, borderWidth: 1,
        borderColor: colors.warning, backgroundColor: colors.surface }}>
      <Feather name="image" size={20} color={colors.warning} />
      <View style={{ flex: 1 }}>
        <Text style={{ fontWeight: "800", color: colors.textMain }}>{n} product{n === 1 ? "" : "s"} need{n === 1 ? "s" : ""} a photo</Text>
        <Text style={{ fontSize: 12, color: colors.textMuted, marginTop: 2 }}>Tap to upload replacements in one step.</Text>
      </View>
      <Feather name="chevron-right" size={18} color={colors.textMuted} />
    </TouchableOpacity>
  );
}
