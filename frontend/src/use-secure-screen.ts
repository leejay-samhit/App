/**
 * Blocks screenshots / screen recording while a sensitive screen is FOCUSED
 * (wallet, KYC, bank, payment). Android sets FLAG_SECURE; iOS hides the
 * screen in recordings. Owner decision, Jun 2027. Focus-based so a tab that
 * stays mounted in the background does not keep blocking the whole app.
 * Needs a new native build; on web it is a no-op.
 */
import { useCallback } from "react";
import { Platform } from "react-native";
import { useFocusEffect } from "expo-router";
import * as ScreenCapture from "expo-screen-capture";

let _seq = 0;

export function useSecureScreen() {
  useFocusEffect(
    useCallback(() => {
      if (Platform.OS === "web") return;
      const key = `secure-screen-${++_seq}`;
      ScreenCapture.preventScreenCaptureAsync(key).catch(() => {});
      return () => { ScreenCapture.allowScreenCaptureAsync(key).catch(() => {}); };
    }, []),
  );
}
