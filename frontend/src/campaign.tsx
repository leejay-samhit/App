/**
 * Campaign rendering (Nov 2026) — the ONE client renderer used by customer
 * screens and by the admin preview. Data comes from /campaigns/active
 * (resolved per delivery pincode). Last good result is cached, so the app
 * renders instantly offline; any failure simply shows the normal Slangcart look.
 */
import React, { useEffect, useState } from "react";
import { Image, StyleSheet, Text, TouchableOpacity, View, ScrollView } from "react-native";
import AsyncStorage from "@react-native-async-storage/async-storage";
import { api, resolveImageUrl as mediaUrl } from "./api";
import { colors, radii } from "./theme";

export type Campaign = {
  id: string; name: string; intensity: number; version: number;
  backgrounds?: Record<string, { image: string; opacity: number }>;
  banner?: { title?: string; subtitle?: string; cta?: string };
  products?: { id: string; name: string; price: number; image_url?: string }[];
};
const KEY = "@app/activeCampaign";
let memo: Campaign | null | undefined;
const subs = new Set<(c: Campaign | null) => void>();

async function refresh() {
  try {
    const pin = (await AsyncStorage.getItem("@app/deliveryPincode")) || undefined;
    const { data } = await api.get("/campaigns/active", { params: pin ? { pincode: pin } : {} });
    memo = data?.campaign || null;
    AsyncStorage.setItem(KEY, JSON.stringify(memo)).catch(() => {});
    subs.forEach((f) => f(memo!));
  } catch { /* keep the last good campaign (or none) */ }
}

let lastFetch = 0;
/** Re-check (e.g. after the delivery pincode changes). Cheap: at most once per 60 s unless forced. */
export function refreshCampaign(force = false) {
  if (force || Date.now() - lastFetch > 60000) { lastFetch = Date.now(); refresh(); }
}

export function useActiveCampaign(): Campaign | null {
  const [c, setC] = useState<Campaign | null>(memo || null);
  useEffect(() => {
    subs.add(setC);
    if (memo === undefined) {
      AsyncStorage.getItem(KEY).then((s) => { if (memo === undefined && s) { setC(JSON.parse(s)); } }).catch(() => {});
      memo = null;
      refreshCampaign(true);
    } else {
      refreshCampaign();
    }
    return () => { subs.delete(setC); };
  }, []);
  return c;
}

/** Soft full-screen artwork behind a screen's content. Never used on money / security screens. */
export function CampaignBackdrop({ screen, campaign }: { screen: string; campaign?: Campaign | null }) {
  const live = useActiveCampaign();
  const c = campaign === undefined ? live : campaign;
  const bg = c?.backgrounds?.[screen];
  if (!bg?.image) return null;
  const uri = `${mediaUrl(bg.image)}${bg.image.includes("?") ? "&" : "?"}v=${c!.version}`;   // versioned → no stale cache
  return (
    <View pointerEvents="none" style={StyleSheet.absoluteFill} testID={`campaign-bg-${screen}`}>
      <Image source={{ uri }} resizeMode="cover" style={[StyleSheet.absoluteFill, { opacity: Math.min(0.6, bg.opacity || 0.18) }]} />
    </View>
  );
}

/** Campaign hero + its eligible products (Shop). */
export function CampaignBanner({ campaign, onOpenProduct }: { campaign?: Campaign | null; onOpenProduct?: (id: string) => void }) {
  const live = useActiveCampaign();
  const c = campaign === undefined ? live : campaign;
  if (!c) return null;
  return (
    <View style={s.wrap} testID="campaign-banner">
      <View style={[s.hero, c.intensity >= 2 && s.heroStrong]}>
        <Text style={s.kicker}>{c.intensity >= 3 ? "🎉 Celebration" : "Special"}</Text>
        <Text style={[s.title, c.intensity >= 2 && { color: colors.primaryFg }]} numberOfLines={2}>{c.banner?.title || c.name}</Text>
        {c.banner?.subtitle ? <Text style={[s.sub, c.intensity >= 2 && { color: colors.primaryFg, opacity: 0.9 }]} numberOfLines={2}>{c.banner.subtitle}</Text> : null}
      </View>
      {c.products?.length ? (
        <ScrollView horizontal showsHorizontalScrollIndicator={false} contentContainerStyle={{ gap: 10, paddingVertical: 10 }}>
          {c.products.slice(0, 12).map((p) => (
            <TouchableOpacity key={p.id} style={s.card} onPress={() => onOpenProduct?.(p.id)} testID={`campaign-product-${p.id}`}>
              {p.image_url ? <Image source={{ uri: mediaUrl(p.image_url) }} style={s.img} /> : <View style={[s.img, { backgroundColor: colors.surfaceMuted }]} />}
              <Text style={s.pname} numberOfLines={2}>{p.name}</Text>
              <Text style={s.price}>₹{Math.round(p.price)}</Text>
            </TouchableOpacity>
          ))}
        </ScrollView>
      ) : null}
    </View>
  );
}

const s = StyleSheet.create({
  wrap: { marginBottom: 12, marginHorizontal: 16 },
  hero: { borderRadius: radii.card, padding: 16, backgroundColor: colors.brand100, borderWidth: 1, borderColor: colors.border },
  heroStrong: { backgroundColor: colors.primary },
  kicker: { fontSize: 11, fontWeight: "800", color: colors.accent, textTransform: "uppercase", letterSpacing: 0.6 },
  title: { fontSize: 20, fontWeight: "900", color: colors.textMain, marginTop: 4 },
  sub: { fontSize: 13, color: colors.textMuted, marginTop: 4 },
  card: { width: 120, backgroundColor: colors.surface, borderRadius: 14, padding: 8, borderWidth: 1, borderColor: colors.border },
  img: { width: "100%", height: 90, borderRadius: 10 },
  pname: { fontSize: 12, fontWeight: "700", color: colors.textMain, marginTop: 6 },
  price: { fontSize: 13, fontWeight: "800", color: colors.primary, marginTop: 2 },
});
