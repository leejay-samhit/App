/**
 * Admin → Image library (Nov 2026). One place for the central photo library:
 * overview counts, look-alike review, the full library and background jobs.
 */
import React, { useState } from "react";
import { StyleSheet, Text, TouchableOpacity, View } from "react-native";
import { SafeAreaView } from "react-native-safe-area-context";
import { Feather } from "@expo/vector-icons";
import { useRouter } from "expo-router";
import { ScrollView } from "react-native";

import { colors, spacing } from "../../src/theme";
import { OverviewTab } from "../../src/image-library/overview-tab";
import { ImageList } from "../../src/image-library/image-list";
import { StorageTab } from "../../src/image-library/storage-tab";
import { CompareSheet } from "../../src/image-library/compare-sheet";
import { ProductsTab } from "../../src/image-library/products-tab";
import { DuplicatesTab } from "../../src/image-library/duplicates-tab";
import { ui } from "../../src/image-library/ui";

type Tab = "overview" | "review" | "products" | "duplicates" | "library" | "storage";
const TABS: { k: Tab; l: string; i: any }[] = [
  { k: "overview", l: "Overview", i: "bar-chart-2" },
  { k: "review", l: "Review", i: "eye" },
  { k: "products", l: "Products", i: "package" },
  { k: "duplicates", l: "Duplicates", i: "copy" },
  { k: "library", l: "Library", i: "grid" },
  { k: "storage", l: "Storage", i: "hard-drive" },
];

export default function AdminImageLibrary() {
  const router = useRouter();
  const [tab, setTab] = useState<Tab>("overview");
  const [open, setOpen] = useState<string | null>(null);
  const [tick, setTick] = useState(0);
  return (
    <SafeAreaView style={st.safe} edges={["top"]}>
      <View style={st.header}>
        <TouchableOpacity onPress={() => router.back()} style={st.iconBtn} testID="il-back" accessibilityLabel="Back"><Feather name="arrow-left" size={20} color={colors.textMain} /></TouchableOpacity>
        <Text style={st.title}>Image library</Text>
      </View>
      <ScrollView horizontal showsHorizontalScrollIndicator={false} style={{ flexGrow: 0, flexShrink: 0 }} contentContainerStyle={st.tabs}>
        {TABS.map((t) => (
          <TouchableOpacity key={t.k} onPress={() => setTab(t.k)} style={[st.tab, tab === t.k && st.tabOn]} testID={`il-tab-${t.k}`}>
            <Feather name={t.i} size={14} color={tab === t.k ? colors.primary : colors.textMuted} />
            <Text style={[ui.chipText, tab === t.k && ui.chipTextOn]}>{t.l}</Text>
          </TouchableOpacity>
        ))}
      </ScrollView>
      <View style={{ flex: 1, paddingHorizontal: spacing.md }}>
        {tab === "overview" ? (
          <ScrollView contentContainerStyle={{ paddingBottom: 60 }}>
            <OverviewTab key={tick} onOpenReview={() => setTab("review")} />
          </ScrollView>
        ) : tab === "review" ? (
          <ImageList key="review" fixedStatus="pending_review" onOpen={setOpen} refreshKey={tick} />
        ) : tab === "products" ? (
          <ProductsTab onOpen={setOpen} refreshKey={tick} />
        ) : tab === "duplicates" ? (
          <DuplicatesTab onChanged={() => setTick((n) => n + 1)} />
        ) : tab === "storage" ? (
          <StorageTab />
        ) : (
          <ImageList key="library" onOpen={setOpen} refreshKey={tick} />
        )}
      </View>
      <CompareSheet id={open} onClose={() => setOpen(null)} onChanged={() => setTick((n) => n + 1)} />
    </SafeAreaView>
  );
}

const st = StyleSheet.create({
  safe: { flex: 1, backgroundColor: colors.bg },
  header: { flexDirection: "row", alignItems: "center", gap: 8, paddingHorizontal: spacing.md, paddingVertical: 8 },
  iconBtn: { width: 44, height: 44, alignItems: "center", justifyContent: "center" },
  title: { flex: 1, fontSize: 18, fontWeight: "800", color: colors.textMain },
  tabs: { flexDirection: "row", gap: 8, paddingHorizontal: spacing.md, marginBottom: 10 },
  tab: { minHeight: 44, paddingHorizontal: 14, borderRadius: 999, borderWidth: 1, borderColor: colors.border, flexDirection: "row", alignItems: "center", justifyContent: "center", gap: 6 },
  tabOn: { borderColor: colors.primary, backgroundColor: colors.surfaceMuted },
});
