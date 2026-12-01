// ----------------------------------------------------------------------------
// Provider location refresh — WHILE THE APP IS OPEN ONLY (Dec 2026)
// ----------------------------------------------------------------------------
// Keeps an approved provider's `service_location` fresh so customers see
// accurate "nearby-first" distances. Google Play rarely approves background
// location for this, so the app no longer asks for "Allow all the time" and
// runs no background location service:
//   • a fix is pushed when the provider goes Available/Busy,
//   • every time the app comes back to the foreground,
//   • and every 10 minutes while the app stays open.
// The server keeps showing the last good location when the app is closed.
// Older builds may still have the old background task registered — it is
// stopped here the first time this code runs.
// ----------------------------------------------------------------------------

import { AppState, AppStateStatus, Platform } from "react-native";
import AsyncStorage from "@react-native-async-storage/async-storage";
import { getAuthToken } from "./api";
import * as Location from "expo-location";

const LEGACY_TASK_NAME = "PROVIDER_LOCATION_TASK_V1";
const LAST_PUSH_KEY = "bg_location_last_push_at_v1";
const LAST_FIX_KEY = "bg_location_last_fix_v1";
const OPEN_INTERVAL_MS = 10 * 60 * 1000;   // while the app is open
const MIN_GAP_MS = 5 * 60 * 1000;          // never push more often than this

let timer: ReturnType<typeof setInterval> | null = null;
let appStateSub: { remove: () => void } | null = null;

async function stopLegacyBackgroundTask() {
  try {
    if (await Location.hasStartedLocationUpdatesAsync(LEGACY_TASK_NAME).catch(() => false)) {
      await Location.stopLocationUpdatesAsync(LEGACY_TASK_NAME);
    }
  } catch { /* nothing registered */ }
}

async function pushIfDue() {
  try {
    const last = parseInt((await AsyncStorage.getItem(LAST_PUSH_KEY)) || "0", 10);
    if (last && Date.now() - last < MIN_GAP_MS) return;
  } catch { /* non-fatal */ }
  await pushLocationNow();
}

// ── Public API ──────────────────────────────────────────────────────────────

/**
 * Ask for "while using the app" location (never "all the time") and keep the
 * pin fresh while the app is open. Idempotent.
 */
export async function startBackgroundProviderLocation(): Promise<{
  ok: boolean;
  reason?: "web" | "permission_fg" | "services_off" | "platform";
}> {
  if (Platform.OS === "web") return { ok: false, reason: "web" };
  try {
    await stopLegacyBackgroundTask();
    const cur = await Location.getForegroundPermissionsAsync();
    const fg = cur.status === "granted" || !cur.canAskAgain ? cur : await Location.requestForegroundPermissionsAsync();
    if (fg.status !== "granted") return { ok: false, reason: "permission_fg" };
    if (!(await Location.hasServicesEnabledAsync())) return { ok: false, reason: "services_off" };
    if (!timer) timer = setInterval(() => { if (AppState.currentState === "active") pushIfDue(); }, OPEN_INTERVAL_MS);
    if (!appStateSub) {
      appStateSub = AppState.addEventListener("change", (st: AppStateStatus) => { if (st === "active") pushIfDue(); });
    }
    return { ok: true };
  } catch {
    return { ok: false, reason: "platform" };
  }
}

/** Stop refreshing (offline / logout). Idempotent. */
export async function stopBackgroundProviderLocation(): Promise<void> {
  if (Platform.OS === "web") return;
  if (timer) { clearInterval(timer); timer = null; }
  if (appStateSub) { appStateSub.remove(); appStateSub = null; }
  await stopLegacyBackgroundTask();
}

/**
 * Cached last successful fix — useful for showing "Last updated N min ago"
 * even when the device is offline. Falls back to null if we've never
 * captured a location.
 */
export async function getCachedLastFix(): Promise<{
  lat: number; lng: number; accuracy_m: number | null; ts: string;
} | null> {
  try {
    const raw = await AsyncStorage.getItem(LAST_FIX_KEY);
    return raw ? JSON.parse(raw) : null;
  } catch {
    return null;
  }
}

/**
 * Force one foreground fix immediately and push to server. Used as the
 * "kick" when the provider first toggles Available.
 */
export async function pushLocationNow(): Promise<boolean> {
  if (Platform.OS === "web") return false;
  try {
    const fg = await Location.getForegroundPermissionsAsync();
    if (fg.status !== "granted") return false;
    const enabled = await Location.hasServicesEnabledAsync();
    if (!enabled) return false;
    const pos = await Location.getCurrentPositionAsync({
      accuracy: Location.Accuracy.Balanced,
    });
    const token = await getAuthToken();
    const base = process.env.EXPO_PUBLIC_BACKEND_URL;
    if (!token || !base) return false;
    const res = await fetch(`${base}/api/service/me/location`, {
      method: "POST",
      headers: { "Content-Type": "application/json", Authorization: `Bearer ${token}` },
      body: JSON.stringify({
        lat: pos.coords.latitude,
        lng: pos.coords.longitude,
        accuracy_m: pos.coords.accuracy ?? null,
        sharing: true,
      }),
    });
    if (res.ok) {
      try {
        await AsyncStorage.setItem(LAST_FIX_KEY, JSON.stringify({
          lat: pos.coords.latitude,
          lng: pos.coords.longitude,
          accuracy_m: pos.coords.accuracy ?? null,
          ts: new Date().toISOString(),
        }));
        await AsyncStorage.setItem(LAST_PUSH_KEY, String(Date.now()));
      } catch {}
      return true;
    }
    return false;
  } catch {
    return false;
  }
}
