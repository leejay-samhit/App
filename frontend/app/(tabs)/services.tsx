// Services tab — reuses the same Shop screen component with its mode fixed
// to "services". This keeps all existing services logic (filters, GPS,
// cards) without code duplication.
import ShopScreen from "./shop";

export default function ServicesScreen() {
  return <ShopScreen forcedMode="services" />;
}
