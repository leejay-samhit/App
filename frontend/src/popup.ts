/**
 * Slangcart popup engine (Nov 2026) — ONE place that shows every
 * application-level message (success, error, warning, info, confirmation,
 * network, authentication, payment, security).
 *
 *   • one popup on screen at a time; others wait in a short queue;
 *   • the same title + message is never queued twice (re-renders, double
 *     taps and repeated API failures collapse into one popup);
 *   • `notify()` (the old cross-platform alert used across the app) routes
 *     here, so every screen gets the same branded dialog on Android, iOS and web.
 * Real OS sheets (fingerprint prompt, permission dialogs) stay native.
 */
export type PopupKind = "success" | "error" | "warning" | "info" | "confirm" | "network" | "auth" | "payment" | "security";

export type PopupButton = { text: string; onPress?: () => void; style?: "cancel" | "destructive" | "default" };

export type PopupOptions = {
  kind?: PopupKind;
  title?: string;
  message?: string;
  buttons?: PopupButton[];
  /** Tap outside / Android back closes it (defaults to true unless it is a confirmation). */
  dismissable?: boolean;
  testID?: string;
};

export type Popup = Required<Pick<PopupOptions, "kind" | "title">> & PopupOptions & { id: number };

export const DEFAULT_TITLES: Record<PopupKind, string> = {
  success: "Successful", error: "Something went wrong", warning: "Please check", info: "Good to know",
  confirm: "Are you sure?", network: "You're offline", auth: "Please sign in again",
  payment: "Payment update", security: "Security check",
};

type Listener = (p: Popup | null) => void;
let current: Popup | null = null;
const queue: Popup[] = [];
const listeners = new Set<Listener>();
let seq = 0;
const recent = new Map<string, number>();

const sig = (o: { title?: string; message?: string }) => `${o.title || ""}\u0000${o.message || ""}`;

function emit() { listeners.forEach((l) => l(current)); }

export function subscribePopup(l: Listener): () => void {
  listeners.add(l);
  l(current);
  return () => { listeners.delete(l); };
}

const ERR = /\b(fail|failed|couldn'?t|could not|cannot|can'?t|error|invalid|wrong|unable|denied|not allowed|rejected|expired|blocked|too many)\b/i;
const NET = /\b(offline|no internet|connection|network|reach the server|timed out|took too long)\b/i;
const OK = /(✅|\b(success|successful|saved|done|added|updated|sent|enabled|is on|turned on|complete|completed|approved|created|copied|deleted|removed|submitted|placed|thank|welcome|verified|restored|confirmed|uploaded|published|cleared)\b)/i;
const WARN = /(⚠️|\b(required|please|check|missing|limit|warning|not available|unavailable|select|choose|enter|first|almost|pending|note)\b)/i;
const PAY = /\b(payment|paid|refund|wallet|upi|razorpay|top-?up|withdraw)/i;
const SEC = /\b(pin|password|otp|fingerprint|biometric|security|sim|device)\b/i;

/** Pick the category for a legacy `notify(title, message, buttons)` call. */
export function inferKind(title = "", message = "", buttons?: PopupButton[]): PopupKind {
  if ((buttons || []).length >= 2) return "confirm";
  const t = `${title} ${message}`;
  if (NET.test(t) && ERR.test(t + " failed")) return "network";
  if (ERR.test(title) || /^⚠️|^❌/.test(title)) return PAY.test(t) ? "payment" : SEC.test(title) ? "security" : "error";
  if (OK.test(title)) return "success";
  if (ERR.test(message) && !OK.test(message)) return "error";
  if (WARN.test(title)) return "warning";
  if (OK.test(message)) return "success";
  return "info";
}

export function showPopup(o: PopupOptions): void {
  const kind = o.kind || inferKind(o.title, o.message, o.buttons);
  const p: Popup = { ...o, kind, title: o.title || DEFAULT_TITLES[kind], id: ++seq };
  const key = sig(p);
  const now = Date.now();
  // Same message already showing / waiting, or shown a moment ago → drop it.
  if ((current && sig(current) === key) || queue.some((q) => sig(q) === key)) return;
  if ((recent.get(key) || 0) > now - 1500) return;
  recent.set(key, now);
  if (recent.size > 50) recent.clear();
  if (!current) { current = p; emit(); } else if (queue.length < 5) queue.push(p);
}

/** Close the current popup (running `button.onPress` if one was tapped) and show the next. */
export function closePopup(button?: PopupButton): void {
  const done = current;
  current = queue.shift() || null;
  emit();
  if (done && button?.onPress) setTimeout(button.onPress, 0);
}

export const popup = {
  success: (message: string, title?: string, onClose?: () => void) =>
    showPopup({ kind: "success", title, message, buttons: [{ text: "Got it", onPress: onClose }] }),
  error: (message: string, title?: string, retry?: () => void) =>
    showPopup({ kind: "error", title, message, buttons: retry ? [{ text: "Close", style: "cancel" }, { text: "Try again", onPress: retry }] : undefined }),
  warning: (message: string, title?: string) => showPopup({ kind: "warning", title, message }),
  info: (message: string, title?: string) => showPopup({ kind: "info", title, message }),
  confirm: (o: { title?: string; message: string; confirmText: string; destructive?: boolean; onConfirm: () => void; onCancel?: () => void }) =>
    showPopup({ kind: "confirm", title: o.title, message: o.message, dismissable: true, buttons: [
      { text: "Cancel", style: "cancel", onPress: o.onCancel },
      { text: o.confirmText, style: o.destructive ? "destructive" : "default", onPress: o.onConfirm },
    ] }),
};
