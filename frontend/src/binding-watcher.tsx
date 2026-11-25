/**
 * Keeps Device Binding + SIM Binding current in the background (Jun 2027).
 *
 * • On sign-in: loads this account's device secret; when the admin requires
 *   device/SIM binding and this installation has never been authorised, it
 *   authorises it once (a revoked device is NOT silently re-authorised — the
 *   customer must tap "Authorise this device" again).
 * • On app resume (throttled to once a minute) and on every SIM change event,
 *   reports the current SIMs so the server can invalidate a binding whose SIM
 *   was removed, swapped or moved to another slot.
 */
import { useEffect, useRef } from "react";
import { AppState } from "react-native";

import { api } from "./api";
import { useAuth } from "./auth";
import {
  clearActiveDevice, loadDeviceCreds, readSimsForServer, registerDevice,
} from "./device-binding";
import { isNativeAvailable, onSimChanged } from "../modules/sim-binding";

export function BindingWatcher() {
  const { user } = useAuth();
  const userId = (user as any)?.id as string | undefined;
  const last = useRef(0);

  useEffect(() => {
    if (!userId) { clearActiveDevice(); return; }
    let alive = true;

    const beat = async (force = false) => {
      if (!isNativeAvailable()) return;
      if (!force && Date.now() - last.current < 60_000) return;
      last.current = Date.now();
      try {
        const reading = await readSimsForServer();
        if (reading.state === "DEVICE_NOT_BOUND") return;
        await api.post("/sim-binding/heartbeat", { reading });
      } catch { /* a missed heartbeat only delays an invalidation */ }
    };

    (async () => {
      const creds = await loadDeviceCreds(userId);
      if (!alive) return;
      if (!creds) {
        try {
          const { data } = await api.get("/verification/binding-status");
          if (alive && data?.stages?.device?.required) await registerDevice(api, userId);
        } catch { /* the verification screen shows the reason */ }
      }
      beat(true);
    })();

    const appSub = AppState.addEventListener("change", (s) => { if (s === "active") beat(); });
    const simSub = onSimChanged(() => beat(true));
    return () => { alive = false; appSub.remove(); simSub.remove(); };
  }, [userId]);

  return null;
}
