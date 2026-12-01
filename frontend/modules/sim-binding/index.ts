/**
 * JS surface of the local `sim-binding` Android module.
 *
 * The native module only exists in a real Android build. On web, on iOS and
 * inside Expo Go it is simply absent — every call then resolves to
 * DEVICE_UNSUPPORTED instead of throwing, so no screen can crash and nothing
 * is ever reported as verified by accident.
 */
import { requireOptionalNativeModule, EventSubscription } from "expo-modules-core";
import { Platform } from "react-native";

export type SimState =
  | "SIM_PRESENT"
  | "SIM_ABSENT"
  | "SIM_STATE_UNKNOWN"
  | "PERMISSION_DENIED"
  | "DEVICE_UNSUPPORTED"
  | "REVALIDATION_REQUIRED";

export type SimReading = {
  state: SimState;
  permissionGranted: boolean;
  slotCount: number;
  hasEsim: boolean;
  isRoaming: boolean;
  mcc: string;
  mnc: string;
  apiLevel: number;
  detail: string;
};

/** One active subscription (SIM 1 / SIM 2 / eSIM). `sim_fp` is salted with
 *  this installation's device secret; no IMEI/IMSI/ICCID/number is exposed. */
export type SimSub = {
  slot_index: number;
  sim_fp: string;
  carrier: string;
  mcc: string;
  mnc: string;
  is_esim: boolean;
};

type NativeSimBinding = {
  isSupported: () => boolean;
  hasPermission: () => boolean;
  getSimStatus: () => Promise<SimReading>;
  listSubscriptions: (salt: string) => Promise<SimReading & { subs: SimSub[] }>;
  addListener: ((event: "onSubscriptionsChanged", cb: (r: SimReading) => void) => EventSubscription)
    & ((event: "onSmsRetrieved", cb: (r: SmsRetrieved) => void) => EventSubscription);
  getAppHash?: () => string;
  startSmsRetriever?: () => Promise<boolean>;
  stopSmsRetriever?: () => void;
};

/** What Google's SMS Retriever handed us — only the 6-digit code, never the SMS text. */
export type SmsRetrieved = { status: "ok" | "timeout" | "no_code" | "error"; code: string };

const native = requireOptionalNativeModule<NativeSimBinding>("SimBinding");

export const isNativeAvailable = (): boolean => Platform.OS === "android" && !!native;

const UNSUPPORTED: SimReading = {
  state: "DEVICE_UNSUPPORTED",
  permissionGranted: false,
  slotCount: 0,
  hasEsim: false,
  isRoaming: false,
  mcc: "",
  mnc: "",
  apiLevel: 0,
  detail: Platform.OS === "android" ? "native_module_missing" : `platform_${Platform.OS}`,
};

export async function readSim(): Promise<SimReading> {
  if (!isNativeAvailable()) return UNSUPPORTED;
  try {
    return await native!.getSimStatus();
  } catch (e: any) {
    return { ...UNSUPPORTED, state: "SIM_STATE_UNKNOWN", detail: String(e?.message || e).slice(0, 80) };
  }
}

export async function listSubscriptions(salt: string): Promise<SimReading & { subs: SimSub[] }> {
  if (!isNativeAvailable()) return { ...UNSUPPORTED, subs: [] };
  try {
    return await native!.listSubscriptions(salt);
  } catch (e: any) {
    return { ...UNSUPPORTED, state: "SIM_STATE_UNKNOWN", detail: String(e?.message || e).slice(0, 80), subs: [] };
  }
}

export function hasSimPermission(): boolean {
  if (!isNativeAvailable()) return false;
  try {
    return native!.hasPermission();
  } catch {
    return false;
  }
}

export function onSimChanged(cb: (r: SimReading) => void): { remove: () => void } {
  if (!isNativeAvailable()) return { remove: () => {} };
  try {
    const sub = native!.addListener("onSubscriptionsChanged", cb);
    return { remove: () => sub.remove() };
  } catch {
    return { remove: () => {} };
  }
}

/** True only on an Android build that contains the SMS Retriever (older builds fall back to Messages). */
export function isRetrieverAvailable(): boolean {
  return isNativeAvailable() && typeof native!.getAppHash === "function" && typeof native!.startSmsRetriever === "function";
}

export function getAppHash(): string {
  if (!isRetrieverAvailable()) return "";
  try { return native!.getAppHash!() || ""; } catch { return ""; }
}

/** Start listening (up to 5 min) BEFORE the code is sent. Resolves false if Play services refused. */
export async function startSmsRetriever(): Promise<boolean> {
  if (!isRetrieverAvailable()) return false;
  try { return !!(await native!.startSmsRetriever!()); } catch { return false; }
}

export function stopSmsRetriever(): void {
  if (!isRetrieverAvailable()) return;
  try { native!.stopSmsRetriever!(); } catch { /* nothing to stop */ }
}

export function onSmsRetrieved(cb: (r: SmsRetrieved) => void): { remove: () => void } {
  if (!isRetrieverAvailable()) return { remove: () => {} };
  try {
    const sub = native!.addListener("onSmsRetrieved", cb);
    return { remove: () => sub.remove() };
  } catch {
    return { remove: () => {} };
  }
}
