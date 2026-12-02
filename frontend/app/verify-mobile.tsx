/**
 * Verify your mobile number (Nov-2026).
 *
 * Replaces the old /payment screen in the sign-up path. A Google or email
 * account with no mobile number yet lands here once; the number is proven
 * with a WhatsApp code and the shop opens. There is NO fee, no membership and
 * no invite code anywhere in this flow.
 */
import React, { useEffect } from "react";
import { View, Text, StyleSheet, TouchableOpacity, ScrollView } from "react-native";
import { SafeAreaView } from "react-native-safe-area-context";
import { useRouter } from "expo-router";
import { Feather } from "@expo/vector-icons";
import { MobileOtpCard } from "../src/mobile-otp-card";
import { SmsVerifyCard, fetchVerificationMethods } from "../src/sms-verify-card";
import { useAuth } from "../src/auth";
import { colors, radii, spacing } from "../src/theme";
import { GlassHero } from "../src/ui/premium";

export default function VerifyMobileScreen() {
  const router = useRouter();
  const { user, refresh } = useAuth();
  const [methods, setMethods] = React.useState({
    whatsappAvailable: true, smsAvailable: false, smsPolicy: "fallback" as "fallback" | "always",
  });
  const [typedMobile, setTypedMobile] = React.useState("");
  React.useEffect(() => { fetchVerificationMethods().then(setMethods); }, []);

  useEffect(() => {
    // Already verified (or arrived by a stale link) — don't make them repeat it.
    if (user?.phone) router.replace("/(tabs)/shop");
  }, [user?.phone, router]);

  return (
    <SafeAreaView style={styles.safe} edges={["top", "bottom"]}>
      <ScrollView contentContainerStyle={styles.body} keyboardShouldPersistTaps="handled">
        {/* BUG-006 (Dec 2026) — same Glass & Cards language as Profile. */}
        <GlassHero icon="smartphone" title="Let's verify your number"
          subtitle="Your number helps us connect your orders and deliveries securely." testID="verify-mobile-hero" />

        <MobileOtpCard
          mode="gate"
          onMobileChange={setTypedMobile}
          onVerified={async () => {
            await refresh();
            router.replace("/(tabs)/shop");
          }}
        />

        {methods.smsAvailable && (methods.smsPolicy === "always" || !methods.whatsappAvailable) ? (
          <>
          <Text style={styles.altHead}>Verify by SMS instead</Text>
          <Text style={styles.altSub}>Your operator&apos;s standard SMS charges may apply.</Text>
          <SmsVerifyCard
            mobile={typedMobile}
            onVerified={async () => {
              await refresh();
              router.replace("/(tabs)/shop");
            }}
          />
          </>
        ) : null}

        <View style={styles.reassure}>
          <Feather name="shield" size={14} color={colors.success} />
          <Text style={styles.reassureText}>
            Free to join — no registration fee and no membership required.
          </Text>
        </View>

        <TouchableOpacity
          onPress={() => router.replace("/(tabs)/shop")}
          style={styles.skipBtn}
          testID="verify-mobile-skip"
        >
          <Text style={styles.skipText}>I&apos;ll do this later</Text>
        </TouchableOpacity>
      </ScrollView>
    </SafeAreaView>
  );
}

const styles = StyleSheet.create({
  safe: { flex: 1, backgroundColor: colors.background },
  body: { padding: spacing.screen, gap: 16, paddingBottom: 48 },
  reassure: {
    flexDirection: "row", alignItems: "center", gap: 8,
    backgroundColor: colors.brand100, borderRadius: 16, padding: 14,
  },
  altHead: { fontSize: 15, fontWeight: "800", color: colors.textMain, marginTop: 4 },
  altSub: { fontSize: 12.5, color: colors.textMuted, marginTop: -10 },
  reassureText: { flex: 1, fontSize: 12.5, color: colors.textMain, fontWeight: "700" },
  skipBtn: { minHeight: 44, alignItems: "center", justifyContent: "center" },
  skipText: { fontSize: 13, fontWeight: "800", color: colors.textMuted },
});
