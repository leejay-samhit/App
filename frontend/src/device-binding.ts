/**
 * Device Binding + SIM Binding client (Jun 2027).
 *
 * Device Binding: this installation asks the server for a device secret once
 * per account. It lives in SecureStore (AsyncStorage on web) and goes out as
 * `X-Slangcart-Device: <device_id>:<secret>` on every call. A copied access
 * token without that secret is NOT this installation.
 *
 * SIM Binding: the native module lists active SIM subscriptions and returns a
 * fingerprint salted with the device secret — so the value is meaningless on
 * any other phone. Nothing here can mark anything verified; only the server
 * decides, after the gateway SMS AND this installation's own SIM re-check.
 */
import AsyncStorage from "@react-native-async-storage/async-storage";
import * as SecureStore from "expo-secure-store";
import { Platform, PermissionsAndroid } from "react-native";
import * as Device from "expo-device";

import { listSubscriptions, isNativeAvailable, SimSub } from "../modules/sim-binding";

const INSTALL_KEY = "slangcart_installation_id";
const credKey = (userId: string) => `slangcart_device_${userId.replace(/[^A-Za-z0-9_.-]/g, "")}`;

type Creds = { device_id: string; device_secret: string };

let activeHeader: string | null = null;
let activeSecret: string | null = null;

async function getItem(k: string): Promise<string | null> {
  if (Platform.OS === "web") return AsyncStorage.getItem(k);
  try { return await SecureStore.getItemAsync(k); } catch { return null; }
}
async function setItem(k: string, v: string): Promise<void> {
  if (Platform.OS === "web") { await AsyncStorage.setItem(k, v); return; }
  await SecureStore.setItemAsync(k, v);
}

function randomId(): string {
  let out = "";
  for (let i = 0; i < 32; i++) out += ((Math.random() * 16) | 0).toString(16);
  return `${Date.now().toString(16)}${out}`;
}

export async function getInstallationId(): Promise<string> {
  let id = await getItem(INSTALL_KEY);
  if (!id) { id = randomId(); await setItem(INSTALL_KEY, id); }
  return id;
}

/** Header value for the request interceptor (sync, cached). */
export const getDeviceHeader = (): string | null => activeHeader;

export async function loadDeviceCreds(userId: string): Promise<Creds | null> {
  const raw = await getItem(credKey(userId));
  if (!raw) { activeHeader = null; activeSecret = null; return null; }
  try {
    const c = JSON.parse(raw) as Creds;
    activeHeader = `${c.device_id}:${c.device_secret}`;
    activeSecret = c.device_secret;
    return c;
  } catch { return null; }
}

export function clearActiveDevice() { activeHeader = null; activeSecret = null; }

/** Ask the server to authorise THIS installation for this account. */
export async function registerDevice(api: any, userId: string): Promise<Creds> {
  const { data } = await api.post("/devices/register", {
    installation_id: await getInstallationId(),
    platform: Platform.OS,
    model: [Device.manufacturer, Device.modelName].filter(Boolean).join(" ").slice(0, 60),
  });
  const creds: Creds = { device_id: data.device_id, device_secret: data.device_secret };
  await setItem(credKey(userId), JSON.stringify(creds));
  activeHeader = `${creds.device_id}:${creds.device_secret}`;
  activeSecret = creds.device_secret;
  return creds;
}

// ───────────────────────── SIM ─────────────────────────

export type PhonePermission = "granted" | "denied" | "blocked" | "unsupported";

export async function checkPhonePermission(): Promise<PhonePermission> {
  if (Platform.OS !== "android" || !isNativeAvailable()) return "unsupported";
  const ok = await PermissionsAndroid.check(PermissionsAndroid.PERMISSIONS.READ_PHONE_STATE);
  return ok ? "granted" : "denied";
}

export async function requestPhonePermission(): Promise<PhonePermission> {
  if (Platform.OS !== "android" || !isNativeAvailable()) return "unsupported";
  const res = await PermissionsAndroid.request(PermissionsAndroid.PERMISSIONS.READ_PHONE_STATE);
  if (res === PermissionsAndroid.RESULTS.GRANTED) return "granted";
  if (res === PermissionsAndroid.RESULTS.NEVER_ASK_AGAIN) return "blocked";
  return "denied";
}

export type SimReadingForServer = { state: string; subs: SimSub[] };

/** Current SIM subscriptions, fingerprinted with this device's secret. */
export async function readSimsForServer(): Promise<SimReadingForServer> {
  if (!activeSecret) return { state: "DEVICE_NOT_BOUND", subs: [] };
  const r = await listSubscriptions(activeSecret);
  return { state: r.state, subs: r.subs || [] };
}
