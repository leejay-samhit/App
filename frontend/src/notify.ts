// Cross-platform alert → the Slangcart popup engine (Nov 2026).
//
// `notify(title, message, buttons)` keeps the old `Alert.alert` signature so
// every existing call site works unchanged, but the message is now shown by
// the branded <PopupHost> on Android, iOS and web alike (Alert.alert was a
// no-op on web and a plain grey OS box on Android). The category (success /
// error / warning / confirmation …) is inferred from the wording and buttons;
// call `popup.*` from ./popup to choose it explicitly.
import { PopupButton, showPopup } from "./popup";

export type NotifyButton = PopupButton;

export function notify(title: string, message?: string, buttons?: NotifyButton[], options?: { cancelable?: boolean }) {
  showPopup({ title, message, buttons, dismissable: options?.cancelable });
}
