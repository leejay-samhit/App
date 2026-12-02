/**
 * Admin · Service Application Management
 *
 * Manage the list of service categories that customers see in the grid and
 * that providers pick when applying. Supports:
 *   - Add new category (with icon name + color)
 *   - Edit existing (name, icon, color, sort order)
 *   - Toggle active/inactive (deactivated categories are hidden from users
 *     but past providers stay linked)
 *   - Delete (only when no providers are using it; otherwise auto-deactivates)
 */
import { useCallback, useState } from "react";
import {
  View,
  Text,
  StyleSheet,
  ScrollView,
  TouchableOpacity,
  ActivityIndicator,
  RefreshControl,
  TextInput,
  Modal,
  Platform,
  KeyboardAvoidingView,
  Image,
} from "react-native";
import { SafeAreaView } from "react-native-safe-area-context";
import { Feather } from "@expo/vector-icons";
import { useFocusEffect, useRouter } from "expo-router";
import * as ImagePicker from "expo-image-picker";
import { api, formatApiError, resolveImageUrl } from "../../src/api";
import { uploadForm } from "../../src/utils/upload";
import { safeServiceIcon, searchServiceIcons } from "../../src/service-icon-library";
import { CategoryReassignSheet } from "../../src/category-reassign";
import { colors, radii, spacing } from "../../src/theme";
import { notify } from "../../src/notify";

/** Stored ref (/api/img/…), data URL or raw base64 → something <Image> can show. */
const visualUri = (v: string) =>
  v.startsWith("/api/") || v.startsWith("http") ? resolveImageUrl(v) : v.startsWith("data:") ? v : `data:image/png;base64,${v}`;
const safeIcon = safeServiceIcon;
const EXTRA_SWATCHES = ["#FFFFFF", "#F6F8F7", "#DDF2E8", "#145C43", "#218565", "#17231E"];

type Category = {
  id: string;
  name: string;
  slug: string;
  icon: string;
  icon_type?: "builtin" | "uploaded" | "ai";
  icon_url?: string | null;
  banner_url?: string | null;
  color: string;
  sort_order: number;
  active: boolean;
  provider_count: number;
};


const COLOR_PRESETS = [
  "#EA580C", "#2563EB", "#0891B2", "#CA8A04", "#9333EA", "#92400E",
  "#475569", "#0EA5E9", "#10B981", "#06B6D4", "#65A30D", "#DC2626",
  "#DB2777", "#7C3AED", "#F59E0B", "#14B8A6",
];

export default function AdminServiceApplicationManagement() {
  const router = useRouter();
  const [items, setItems] = useState<Category[]>([]);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [editing, setEditing] = useState<Category | null>(null);
  const [creating, setCreating] = useState(false);

  const load = useCallback(async () => {
    try {
      const r = await api.get<{ categories: Category[] }>("/admin/service-categories");
      setItems(r.data.categories || []);
    } catch (e) {
      console.warn(e);
    } finally {
      setLoading(false);
      setRefreshing(false);
    }
  }, []);

  useFocusEffect(useCallback(() => { load(); }, [load]));

  const [reassignFor, setReassignFor] = useState<Category | null>(null);
  const providersBlocked = (e: any) => e?.response?.data?.detail?.code === "providers_assigned";

  const onToggleActive = async (cat: Category) => {
    try {
      await api.patch(`/admin/service-categories/${cat.id}`, { active: !cat.active });
      await load();
    } catch (e) {
      if (providersBlocked(e)) return setReassignFor(cat);     // move providers first
      notify("Could not update", formatApiError(e));
    }
  };

  const onDelete = (cat: Category) => {
    notify(
      `Delete "${cat.name}"?`,
      cat.provider_count > 0
        ? `${cat.provider_count} provider${cat.provider_count === 1 ? " uses" : "s use"} this category. You'll move them to another category first; the old category is then switched off (kept, not deleted).`
        : "This category will be permanently removed.",
      [
        { text: "Cancel", style: "cancel" },
        {
          text: cat.provider_count > 0 ? "Deactivate" : "Delete",
          style: "destructive",
          onPress: async () => {
            try {
              const r = await api.delete(`/admin/service-categories/${cat.id}`);
              await load();
              if (r.data?.deactivated) {
                notify("Deactivated", `Category hidden from users but kept for ${r.data.providers_using} existing provider(s).`);
              }
            } catch (e) {
              if (providersBlocked(e)) return setReassignFor(cat);
              notify("Could not delete", formatApiError(e));
            }
          },
        },
      ],
    );
  };

  if (loading) {
    return (
      <SafeAreaView style={styles.safe}>
        <View style={styles.center}><ActivityIndicator color={colors.primary} /></View>
      </SafeAreaView>
    );
  }

  return (
    <SafeAreaView style={styles.safe} edges={["top"]}>
      <ScrollView
        contentContainerStyle={styles.container}
        refreshControl={<RefreshControl refreshing={refreshing} onRefresh={() => { setRefreshing(true); load(); }} />}
      >
        <View style={styles.header}>
          <TouchableOpacity onPress={() => router.back()} style={styles.backBtn}>
            <Feather name="chevron-left" size={20} color={colors.textMain} />
          </TouchableOpacity>
          <View style={{ flex: 1 }}>
            <Text style={styles.overline}>ADMIN</Text>
            <Text style={styles.title}>Service Application Management</Text>
          </View>
        </View>

        <Text style={styles.helper}>
          These are the categories customers browse and providers apply under. Add, edit, reorder
          (via Sort #), or deactivate as your service portfolio evolves.
        </Text>

        <TouchableOpacity style={styles.newBtn} onPress={() => setCreating(true)} testID="cat-new">
          <Feather name="plus" size={16} color={colors.primaryFg} />
          <Text style={styles.newBtnText}>  Add new category</Text>
        </TouchableOpacity>

        <View style={styles.viewBookingsRow}>
          <TouchableOpacity
            style={styles.softLinkBtn}
            onPress={() => router.push("/admin/service-applications" as any)}
          >
            <Feather name="clipboard" size={14} color={colors.primary} />
            <Text style={styles.softLinkText}>  Review pending provider applications →</Text>
          </TouchableOpacity>
        </View>

        <Text style={styles.sectionLabel}>{items.length} CATEGORIES</Text>

        {items.length === 0 ? (
          <View style={styles.empty}>
            <Feather name="grid" size={28} color={colors.textMuted} />
            <Text style={styles.emptyText}>No categories yet — add the first one.</Text>
          </View>
        ) : (
          <View style={styles.list}>
            {items.map((c) => (
              <View key={c.id} style={[styles.row, !c.active && { opacity: 0.55 }]}>
                <View style={[styles.iconWrap, { backgroundColor: c.color + "20", overflow: "hidden" }]}>
                  {c.icon_url ? (
                    <Image source={{ uri: resolveImageUrl(`${c.icon_url}?w=160`) }} style={{ width: "100%", height: "100%" }} resizeMode="cover" testID={`cat-row-img-${c.id}`} />
                  ) : (
                    <Feather name={safeIcon(c.icon) as any} size={20} color={c.color} />
                  )}
                </View>
                <View style={{ flex: 1 }}>
                  <View style={{ flexDirection: "row", alignItems: "center", gap: 6 }}>
                    <Text style={styles.rowName}>{c.name}</Text>
                    {!c.active ? (
                      <View style={styles.inactiveBadge}>
                        <Text style={styles.inactiveBadgeText}>INACTIVE</Text>
                      </View>
                    ) : null}
                  </View>
                  <Text style={styles.rowMeta}>
                    {c.slug} · sort #{c.sort_order} · {c.provider_count} provider{c.provider_count === 1 ? "" : "s"}
                  </Text>
                </View>
                <TouchableOpacity onPress={() => onToggleActive(c)} style={styles.iconBtn} testID={`toggle-${c.slug}`}>
                  <Feather name={c.active ? "eye" : "eye-off"} size={16} color={colors.textMuted} />
                </TouchableOpacity>
                <TouchableOpacity
                  onPress={() => router.push({
                    pathname: "/admin/subcategories/[parentId]",
                    params: { parentId: c.id, parentName: c.name },
                  } as any)}
                  style={styles.iconBtn}
                  testID={`subs-${c.slug}`}
                >
                  <Feather name="layers" size={16} color={colors.textMuted} />
                </TouchableOpacity>
                <TouchableOpacity onPress={() => setEditing(c)} style={styles.iconBtn} testID={`edit-${c.slug}`}>
                  <Feather name="edit-2" size={16} color={colors.primary} />
                </TouchableOpacity>
                <TouchableOpacity onPress={() => onDelete(c)} style={styles.iconBtn} testID={`del-${c.slug}`}>
                  <Feather name="trash-2" size={16} color={colors.error} />
                </TouchableOpacity>
              </View>
            ))}
          </View>
        )}
      </ScrollView>

      <CategoryEditor
        visible={creating || editing !== null}
        category={editing}
        onClose={() => { setCreating(false); setEditing(null); }}
        onSaved={() => { setCreating(false); setEditing(null); load(); }}
      />
      <CategoryReassignSheet from={reassignFor} all={items as any} onClose={() => setReassignFor(null)}
        onDone={() => { setReassignFor(null); load(); }} />
    </SafeAreaView>
  );
}

// ============================================================================
// Editor modal
// ============================================================================
function CategoryEditor({
  visible,
  category,
  onClose,
  onSaved,
}: {
  visible: boolean;
  category: Category | null;
  onClose: () => void;
  onSaved: () => void;
}) {
  const isEdit = !!category;
  const [name, setName] = useState(category?.name || "");
  const [icon, setIcon] = useState(category?.icon || "briefcase");
  const [iconQuery, setIconQuery] = useState("");
  const [color, setColor] = useState(category?.color || "#2563EB");
  // Feature 2 — three optional overrides; "" = use the default look.
  const [iconColor, setIconColor] = useState<string>((category as any)?.icon_color || "");
  const [iconBg, setIconBg] = useState<string>((category as any)?.icon_background || "");
  const [cardBg, setCardBg] = useState<string>((category as any)?.background || "");
  const [sortOrder, setSortOrder] = useState(String(category?.sort_order ?? 999));
  const [saving, setSaving] = useState(false);

  // June 2026 — persistent image fields (lives on the category doc)
  // Hydrated from the existing category on open; set when admin taps
  // "Apply as icon" / "Apply as banner" on a freshly-generated AI image.
  const [imageB64, setImageB64]   = useState<string | null>(category?.image_b64 || null);
  const [bannerB64, setBannerB64] = useState<string | null>(category?.banner_b64 || null);
  // BUG-007 — only changed visuals are sent; the source decides icon_type.
  const [imgDirty, setImgDirty] = useState(false);
  const [bannerDirty, setBannerDirty] = useState(false);
  const [iconSource, setIconSource] = useState<"uploaded" | "ai">("uploaded");
  const [uploadPct, setUploadPct] = useState<number | null>(null);
  const setIconImage = (v: string, src: "uploaded" | "ai") => { setImageB64(v); setIconSource(src); setImgDirty(true); };
  const setBannerImage = (v: string) => { setBannerB64(v); setBannerDirty(true); };
  const pickAndUpload = async (target: "icon" | "banner") => {
    try {
      const r = await ImagePicker.launchImageLibraryAsync({ mediaTypes: ["images"], quality: 0.9 });
      if (r.canceled || !r.assets?.length) return;
      const a = r.assets[0];
      if (a.fileSize && a.fileSize > 5 * 1024 * 1024) return notify("Image too large", "Please choose an image under 5 MB.");
      setUploadPct(0);
      const res = await uploadForm<{ url: string }>("/admin/service-categories/upload", a.uri, {
        name: a.fileName || "category.jpg", onProgress: setUploadPct,
      });
      if (target === "icon") setIconImage(res.url, "uploaded"); else setBannerImage(res.url);
      notify("Uploaded", "Tap Save to use it for this category.");
    } catch (e) {
      notify("Upload failed", formatApiError(e));
    } finally { setUploadPct(null); }
  };

  // ── AI helpers (inline; June 2026 — replaces the standalone /admin/ai-tools page) ──
  const [aiOpen, setAiOpen] = useState(false);
  const [aiTab, setAiTab] = useState<"text" | "image">("text");
  const [aiPrompt, setAiPrompt] = useState("");
  const [aiTone, setAiTone] = useState("professional");
  const [aiOutput, setAiOutput] = useState("");
  const [aiBusy, setAiBusy] = useState(false);
  const [aiImgStyle, setAiImgStyle] = useState<"flat-icon" | "illustration" | "banner" | "hero">("flat-icon");
  const [aiImgB64, setAiImgB64] = useState<string | null>(null);
  const [aiImgBusy, setAiImgBusy] = useState(false);

  const aiGenText = async () => {
    const prompt = (aiPrompt || name).trim();
    if (!prompt) return notify("Prompt or name required");
    setAiBusy(true); setAiOutput("");
    try {
      const { data } = await api.post<{ ok: boolean; text: string }>("/admin/ai/text", {
        kind: "category_description",
        prompt,
        tone: aiTone,
      });
      setAiOutput(data.text || "");
    } catch (e) {
      notify("AI error", formatApiError(e));
    } finally {
      setAiBusy(false);
    }
  };
  const aiGenImage = async () => {
    const prompt = (aiPrompt || name).trim();
    if (!prompt) return notify("Prompt or name required");
    setAiImgBusy(true); setAiImgB64(null);
    try {
      const { data } = await api.post<{ ok: boolean; image_b64: string; mime_type: string }>("/admin/ai/image", {
        prompt, style: aiImgStyle,
      });
      if (data.image_b64) setAiImgB64(`data:${data.mime_type || "image/png"};base64,${data.image_b64}`);
    } catch (e) {
      notify("AI error", formatApiError(e));
    } finally {
      setAiImgBusy(false);
    }
  };

  const save = async () => {
    if (!name.trim() || name.trim().length < 2) return notify("Name required", "At least 2 characters.");
    setSaving(true);
    try {
      const body: any = {
        name: name.trim(),
        icon: safeIcon(icon),
        color: color || "#2563EB",
        sort_order: Number(sortOrder) || 0,
        icon_color: iconColor, icon_background: iconBg, background: cardBg,
      };
      // Only changed visuals: stored ref (/api/img/…), AI data URL (stored by the
      // server on Save) or "" to go back to the built-in icon.
      if (imgDirty) { body.image_b64 = imageB64 || ""; if (imageB64) body.icon_source = iconSource; }
      if (bannerDirty) body.banner_b64 = bannerB64 || "";
      if (isEdit && category) {
        await api.patch(`/admin/service-categories/${category.id}`, body);
      } else {
        await api.post("/admin/service-categories", body);
      }
      onSaved();
    } catch (e) {
      notify("Could not save", formatApiError(e));
    } finally {
      setSaving(false);
    }
  };

  return (
    <Modal
      visible={visible}
      transparent
      animationType="slide"
      onRequestClose={onClose}
      onShow={() => {
        // re-init form from `category` whenever sheet opens
        setName(category?.name || "");
        setIcon(category?.icon || "briefcase");
        setIconQuery("");
        setColor(category?.color || "#2563EB");
        setIconColor((category as any)?.icon_color || "");
        setIconBg((category as any)?.icon_background || "");
        setCardBg((category as any)?.background || "");
        setSortOrder(String(category?.sort_order ?? 999));
        setImageB64(category?.icon_url || category?.image_b64 || null);
        setBannerB64(category?.banner_url || category?.banner_b64 || null);
        setImgDirty(false); setBannerDirty(false);
        // reset AI panel between openings
        setAiOpen(false);
        setAiPrompt("");
        setAiOutput("");
        setAiImgB64(null);
      }}
    >
      <KeyboardAvoidingView behavior={Platform.OS === "ios" ? "padding" : "height"} style={{ flex: 1 }}>
        <TouchableOpacity activeOpacity={1} onPress={onClose} style={styles.modalBackdrop}>
          <TouchableOpacity activeOpacity={1} onPress={() => {}} style={styles.modalSheet}>
            <View style={styles.modalHandle} />
            <Text style={styles.modalTitle}>{isEdit ? "Edit category" : "New category"}</Text>

            <ScrollView contentContainerStyle={{ paddingBottom: 20 }} showsVerticalScrollIndicator={false}>
              {/* Live preview */}
              <View style={[styles.preview, cardBg ? { backgroundColor: cardBg } : null]} testID="cat-live-preview">
                <View style={[styles.previewIconWrap, { backgroundColor: iconBg || color + "20", overflow: "hidden" }]}>
                  {imageB64 ? (
                    <Image
                      source={{ uri: visualUri(imageB64) }}
                      style={{ width: "100%", height: "100%" }}
                      resizeMode="cover"
                    />
                  ) : (
                    <Feather name={safeIcon(icon) as any} size={28} color={iconColor || color} />
                  )}
                </View>
                <Text style={styles.previewName}>{name || "Category name"}</Text>
                <Text style={styles.previewHint}>Exactly how customers see this tile</Text>
              </View>

              {/* Currently-applied AI images — quick visual + clear */}
              {(imageB64 || bannerB64) ? (
                <View style={{ flexDirection: "row", gap: 8, marginTop: 4, marginBottom: 8 }}>
                  {imageB64 ? (
                    <View style={{ flex: 1, padding: 8, borderRadius: 10, backgroundColor: colors.surfaceMuted, borderWidth: 1, borderColor: colors.border, alignItems: "center" }}>
                      <Text style={{ fontSize: 10, fontWeight: "800", color: colors.textMuted, letterSpacing: 1 }}>ICON</Text>
                      <Image
                        source={{ uri: visualUri(imageB64) }}
                        style={{ width: 48, height: 48, borderRadius: 8, marginTop: 4 }}
                      />
                      <TouchableOpacity onPress={() => setIconImage("", "uploaded")} style={{ marginTop: 6 }} testID="cat-clear-icon">
                        <Text style={{ fontSize: 10, color: colors.error, fontWeight: "700" }}>Remove</Text>
                      </TouchableOpacity>
                    </View>
                  ) : null}
                  {bannerB64 ? (
                    <View style={{ flex: 1, padding: 8, borderRadius: 10, backgroundColor: colors.surfaceMuted, borderWidth: 1, borderColor: colors.border, alignItems: "center" }}>
                      <Text style={{ fontSize: 10, fontWeight: "800", color: colors.textMuted, letterSpacing: 1 }}>BANNER</Text>
                      <Image
                        source={{ uri: visualUri(bannerB64) }}
                        style={{ width: 84, height: 30, borderRadius: 6, marginTop: 4 }}
                        resizeMode="cover"
                      />
                      <TouchableOpacity onPress={() => setBannerImage("")} style={{ marginTop: 6 }} testID="cat-clear-banner">
                        <Text style={{ fontSize: 10, color: colors.error, fontWeight: "700" }}>Remove</Text>
                      </TouchableOpacity>
                    </View>
                  ) : null}
                </View>
              ) : null}

              <View style={{ flexDirection: "row", gap: 8, marginBottom: 8 }}>
                <TouchableOpacity onPress={() => pickAndUpload("icon")} disabled={uploadPct !== null} style={styles.uploadBtn} testID="cat-upload-icon">
                  <Feather name="upload" size={14} color={colors.primary} />
                  <Text style={styles.uploadText}>Upload icon image</Text>
                </TouchableOpacity>
                <TouchableOpacity onPress={() => pickAndUpload("banner")} disabled={uploadPct !== null} style={styles.uploadBtn} testID="cat-upload-banner">
                  <Feather name="upload" size={14} color={colors.primary} />
                  <Text style={styles.uploadText}>Upload banner</Text>
                </TouchableOpacity>
              </View>
              {uploadPct !== null ? (
                <Text style={styles.uploadHint} testID="cat-upload-progress">Uploading… {uploadPct}%</Text>
              ) : (
                <Text style={styles.uploadHint}>PNG, JPG, JPEG or WEBP · up to 5 MB. Remove the image to go back to the built-in icon.</Text>
              )}

              <Text style={styles.label}>Name</Text>
              <TextInput
                style={styles.input}
                value={name}
                onChangeText={setName}
                placeholder="e.g. Plumber"
                placeholderTextColor={colors.textMuted}
                maxLength={40}
                testID="cat-name-input"
              />

              {/* June 2026 — inline AI helper (replaces the standalone
                  /admin/ai-tools page per user request). Toggle the panel to
                  generate category descriptions / icons inside the editor. */}
              <TouchableOpacity
                onPress={() => setAiOpen((v) => !v)}
                style={{
                  flexDirection: "row", alignItems: "center", justifyContent: "center",
                  backgroundColor: aiOpen ? colors.surfaceMuted : "#0EA5E9",
                  paddingVertical: 10, paddingHorizontal: 14,
                  borderRadius: 999, marginTop: 10, alignSelf: "flex-start",
                  borderWidth: aiOpen ? 1 : 0, borderColor: colors.border,
                }}
                testID="cat-ai-helper"
              >
                <Feather name="zap" size={13} color={aiOpen ? colors.primary : "#fff"} />
                <Text style={{ color: aiOpen ? colors.primary : "#fff", fontWeight: "800", fontSize: 12 }}>
                  {"  "}{aiOpen ? "Hide AI helper" : "Generate description / icon with AI"}
                </Text>
              </TouchableOpacity>

              {aiOpen ? (
                <View style={{
                  marginTop: 10, padding: 12, borderRadius: 12,
                  backgroundColor: colors.surface,
                  borderWidth: 1, borderColor: colors.border,
                }}>
                  {/* Tab switcher */}
                  <View style={{ flexDirection: "row", gap: 6, marginBottom: 10 }}>
                    {(["text", "image"] as const).map((t) => (
                      <TouchableOpacity
                        key={t}
                        onPress={() => setAiTab(t)}
                        style={{
                          flex: 1, paddingVertical: 8, borderRadius: 999,
                          backgroundColor: aiTab === t ? colors.primary : colors.surfaceMuted,
                          alignItems: "center", flexDirection: "row", justifyContent: "center",
                        }}
                      >
                        <Feather name={t === "text" ? "type" : "image"} size={13} color={aiTab === t ? "#fff" : colors.textMain} />
                        <Text style={{ fontSize: 12, fontWeight: "800", color: aiTab === t ? "#fff" : colors.textMain }}>
                          {"  "}{t === "text" ? "Description" : "Image"}
                        </Text>
                      </TouchableOpacity>
                    ))}
                  </View>

                  <Text style={{ fontSize: 10, letterSpacing: 1, fontWeight: "800", color: colors.textMuted, marginBottom: 6 }}>
                    PROMPT (defaults to category name)
                  </Text>
                  <TextInput
                    style={[styles.input, { minHeight: 60, textAlignVertical: "top" }]}
                    value={aiPrompt}
                    onChangeText={setAiPrompt}
                    placeholder={name ? `e.g. "${name} — home services"` : "Describe what to generate"}
                    placeholderTextColor={colors.textMuted}
                    multiline
                  />

                  {aiTab === "text" ? (
                    <>
                      <Text style={{ fontSize: 10, letterSpacing: 1, fontWeight: "800", color: colors.textMuted, marginTop: 10, marginBottom: 6 }}>TONE</Text>
                      <View style={{ flexDirection: "row", gap: 6, flexWrap: "wrap" }}>
                        {["professional", "friendly", "bold", "concise"].map((tn) => (
                          <TouchableOpacity
                            key={tn}
                            onPress={() => setAiTone(tn)}
                            style={{
                              paddingHorizontal: 10, paddingVertical: 6, borderRadius: 999,
                              backgroundColor: aiTone === tn ? colors.primary : colors.surfaceMuted,
                              borderWidth: 1, borderColor: aiTone === tn ? colors.primary : colors.border,
                            }}
                          >
                            <Text style={{ fontSize: 11, fontWeight: "700", color: aiTone === tn ? "#fff" : colors.textMain }}>{tn}</Text>
                          </TouchableOpacity>
                        ))}
                      </View>
                      <TouchableOpacity
                        onPress={aiGenText}
                        disabled={aiBusy}
                        style={{
                          flexDirection: "row", alignItems: "center", justifyContent: "center",
                          backgroundColor: colors.primary, paddingVertical: 12, borderRadius: 10, marginTop: 12,
                          opacity: aiBusy ? 0.6 : 1,
                        }}
                        testID="cat-ai-text-gen"
                      >
                        {aiBusy ? <ActivityIndicator color="#fff" /> : <Feather name="zap" size={14} color="#fff" />}
                        <Text style={{ color: "#fff", fontWeight: "800", fontSize: 13 }}>{aiBusy ? "  Thinking…" : "  Generate"}</Text>
                      </TouchableOpacity>
                      {aiOutput ? (
                        <View style={{ marginTop: 12, padding: 10, backgroundColor: colors.background, borderRadius: 10, borderWidth: 1, borderColor: colors.border }}>
                          <Text style={{ fontSize: 13, color: colors.textMain, lineHeight: 19 }} selectable>{aiOutput}</Text>
                        </View>
                      ) : null}
                    </>
                  ) : (
                    <>
                      <Text style={{ fontSize: 10, letterSpacing: 1, fontWeight: "800", color: colors.textMuted, marginTop: 10, marginBottom: 6 }}>STYLE</Text>
                      <View style={{ flexDirection: "row", gap: 6, flexWrap: "wrap" }}>
                        {(["flat-icon", "illustration", "banner", "hero"] as const).map((st) => (
                          <TouchableOpacity
                            key={st}
                            onPress={() => setAiImgStyle(st)}
                            style={{
                              paddingHorizontal: 10, paddingVertical: 6, borderRadius: 999,
                              backgroundColor: aiImgStyle === st ? colors.primary : colors.surfaceMuted,
                              borderWidth: 1, borderColor: aiImgStyle === st ? colors.primary : colors.border,
                            }}
                          >
                            <Text style={{ fontSize: 11, fontWeight: "700", color: aiImgStyle === st ? "#fff" : colors.textMain }}>{st}</Text>
                          </TouchableOpacity>
                        ))}
                      </View>
                      <TouchableOpacity
                        onPress={aiGenImage}
                        disabled={aiImgBusy}
                        style={{
                          flexDirection: "row", alignItems: "center", justifyContent: "center",
                          backgroundColor: colors.primary, paddingVertical: 12, borderRadius: 10, marginTop: 12,
                          opacity: aiImgBusy ? 0.6 : 1,
                        }}
                        testID="cat-ai-image-gen"
                      >
                        {aiImgBusy ? <ActivityIndicator color="#fff" /> : <Feather name="image" size={14} color="#fff" />}
                        <Text style={{ color: "#fff", fontWeight: "800", fontSize: 13 }}>{aiImgBusy ? "  Painting…" : "  Generate image"}</Text>
                      </TouchableOpacity>
                      {aiImgB64 ? (
                        <View style={{ marginTop: 12, padding: 10, backgroundColor: colors.background, borderRadius: 10, borderWidth: 1, borderColor: colors.border, alignItems: "center" }}>
                          <View style={{ width: "100%", aspectRatio: 1.4, backgroundColor: colors.surfaceMuted, borderRadius: 8, overflow: "hidden" }}>
                            <Image source={{ uri: aiImgB64 }} style={{ width: "100%", height: "100%" }} resizeMode="contain" />
                          </View>
                          {/* June 2026 — one-tap "Apply" buttons. Sets the
                              base64 string into form state; Save persists
                              it to the category doc. Strip the data URL
                              prefix so backend stores pure base64. */}
                          <View style={{ flexDirection: "row", gap: 8, marginTop: 10, width: "100%" }}>
                            <TouchableOpacity
                              onPress={() => {
                                setIconImage(aiImgB64, "ai");
                                notify("Accepted", "Tap Save — the image is stored permanently and shown to customers only after Save succeeds.");
                              }}
                              style={{ flex: 1, paddingVertical: 10, borderRadius: 10, backgroundColor: "#10B981", flexDirection: "row", alignItems: "center", justifyContent: "center" }}
                              testID="cat-ai-apply-icon"
                            >
                              <Feather name="image" size={14} color="#fff" />
                              <Text style={{ color: "#fff", fontSize: 12, fontWeight: "800" }}>{"  "}Apply as icon</Text>
                            </TouchableOpacity>
                            <TouchableOpacity
                              onPress={() => {
                                setBannerImage(aiImgB64);
                                notify("Accepted", "Tap Save — the banner is stored permanently only after Save succeeds.");
                              }}
                              style={{ flex: 1, paddingVertical: 10, borderRadius: 10, backgroundColor: "#8B5CF6", flexDirection: "row", alignItems: "center", justifyContent: "center" }}
                              testID="cat-ai-apply-banner"
                            >
                              <Feather name="image" size={14} color="#fff" />
                              <Text style={{ color: "#fff", fontSize: 12, fontWeight: "800" }}>{"  "}Apply as banner</Text>
                            </TouchableOpacity>
                          </View>
                          <Text style={{ fontSize: 10, color: colors.textMuted, marginTop: 6, textAlign: "center" }}>
                            Pick one — &quot;Apply as icon&quot; sets the small image, &quot;Apply as banner&quot; sets the wide hero image.
                          </Text>
                        </View>
                      ) : null}
                    </>
                  )}
                </View>
              ) : null}

              {/* Nov-2026 — the same picker, now backed by a much larger
                  labelled library covering local trades. Search by trade name
                  ("cctv", "ac", "plumber") or by icon name. */}
              <Text style={styles.label}>Icon</Text>
              <View style={styles.iconSearchRow}>
                <Feather name="search" size={14} color={colors.textMuted} />
                <TextInput
                  value={iconQuery}
                  onChangeText={setIconQuery}
                  placeholder="Search icons — cctv, plumber, ac, salon…"
                  placeholderTextColor={colors.textMuted}
                  style={styles.iconSearchInput}
                  autoCorrect={false}
                  testID="cat-icon-search"
                />
                {iconQuery ? (
                  <TouchableOpacity onPress={() => setIconQuery("")} hitSlop={8}>
                    <Feather name="x" size={14} color={colors.textMuted} />
                  </TouchableOpacity>
                ) : null}
              </View>
              {searchServiceIcons(iconQuery).map((grp) => (
                <View key={grp.group}>
                  <Text style={styles.iconGroupLabel}>{grp.group.toUpperCase()}</Text>
                  <View style={styles.pickerGrid}>
                    {grp.icons.map((it) => {
                      const sel = icon === it.name;
                      return (
                        <TouchableOpacity
                          key={`${grp.group}-${it.name}`}
                          onPress={() => setIcon(it.name)}
                          style={[styles.pickerTile, sel && { borderColor: color, borderWidth: 2 }]}
                          accessibilityLabel={it.label}
                          testID={`cat-icon-${it.name}`}
                        >
                          <Feather name={it.name as any} size={18} color={sel ? color : colors.textMain} />
                        </TouchableOpacity>
                      );
                    })}
                  </View>
                </View>
              ))}
              {searchServiceIcons(iconQuery).length === 0 ? (
                <Text style={{ fontSize: 12, color: colors.textMuted, marginTop: 8 }}>
                  No icon matches that search.
                </Text>
              ) : null}

              <Text style={styles.label}>Color</Text>
              <View style={styles.pickerGrid}>
                {COLOR_PRESETS.map((cl) => {
                  const sel = color === cl;
                  return (
                    <TouchableOpacity
                      key={cl}
                      onPress={() => setColor(cl)}
                      style={[
                        styles.colorTile,
                        { backgroundColor: cl, borderWidth: sel ? 3 : 1, borderColor: sel ? colors.textMain : colors.border },
                      ]}
                    />
                  );
                })}
              </View>

              {([
                ["Icon colour", iconColor, setIconColor, "cat-icon-color"],
                ["Icon background", iconBg, setIconBg, "cat-icon-bg"],
                ["Card background", cardBg, setCardBg, "cat-card-bg"],
              ] as const).map(([label, val, set, tid]) => (
                <View key={tid}>
                  <View style={{ flexDirection: "row", alignItems: "center", justifyContent: "space-between" }}>
                    <Text style={styles.label}>{label}</Text>
                    <TouchableOpacity onPress={() => set("")} testID={`${tid}-default`} style={{ minHeight: 32, justifyContent: "center" }}>
                      <Text style={{ fontSize: 12, fontWeight: "700", color: val ? colors.primary : colors.textMuted }}>
                        {val ? "Reset to default" : "Default"}
                      </Text>
                    </TouchableOpacity>
                  </View>
                  <View style={styles.pickerGrid}>
                    {[...EXTRA_SWATCHES, ...COLOR_PRESETS].map((cl) => (
                      <TouchableOpacity key={cl} onPress={() => set(cl)} testID={`${tid}-${cl.slice(1)}`}
                        style={[styles.colorTile, { backgroundColor: cl, borderWidth: val === cl ? 3 : 1, borderColor: val === cl ? colors.textMain : colors.border }]} />
                    ))}
                  </View>
                  <TextInput value={val} onChangeText={(t) => set(t.trim().slice(0, 7).toUpperCase())} autoCapitalize="characters"
                    placeholder="Custom #RRGGBB" placeholderTextColor={colors.textMuted} testID={`${tid}-hex`}
                    style={[styles.input, val && !/^#[0-9A-Fa-f]{6}$/.test(val) ? { borderColor: colors.error } : null]} />
                </View>
              ))}

              <Text style={styles.label}>Sort order (lower = appears first)</Text>
              <TextInput
                style={styles.input}
                value={sortOrder}
                onChangeText={setSortOrder}
                keyboardType="numeric"
                placeholder="999"
                placeholderTextColor={colors.textMuted}
              />

              <View style={{ flexDirection: "row", gap: 10, marginTop: 18 }}>
                <TouchableOpacity onPress={onClose} style={styles.cancelBtn} testID="cat-cancel">
                  <Text style={styles.cancelText}>Cancel</Text>
                </TouchableOpacity>
                <TouchableOpacity onPress={save} disabled={saving} style={[styles.saveBtn, saving && { opacity: 0.6 }]} testID="cat-save">
                  {saving ? <ActivityIndicator color={colors.primaryFg} /> : <Text style={styles.saveText}>{isEdit ? "Save changes" : "Create"}</Text>}
                </TouchableOpacity>
              </View>
            </ScrollView>
          </TouchableOpacity>
        </TouchableOpacity>
      </KeyboardAvoidingView>
    </Modal>
  );
}

const styles = StyleSheet.create({
  uploadBtn: { flex: 1, minHeight: 44, borderRadius: 12, borderWidth: 1.5, borderColor: colors.primary, flexDirection: "row",
    alignItems: "center", justifyContent: "center", gap: 6, backgroundColor: colors.surface },
  uploadText: { fontSize: 12.5, fontWeight: "800", color: colors.primary },
  uploadHint: { fontSize: 11.5, color: colors.textMuted, marginBottom: 10 },
  safe: { flex: 1, backgroundColor: colors.background },
  center: { flex: 1, alignItems: "center", justifyContent: "center" },
  container: { padding: spacing.lg, paddingBottom: 60 },
  header: { flexDirection: "row", alignItems: "center", gap: 10, marginBottom: 6 },
  backBtn: { padding: 6 },
  overline: { fontSize: 11, fontWeight: "700", letterSpacing: 1, color: colors.textMuted },
  title: { fontSize: 22, fontWeight: "800", color: colors.textMain },
  helper: { color: colors.textMuted, fontSize: 12, marginTop: 6, marginBottom: 16, lineHeight: 17 },
  newBtn: {
    flexDirection: "row", alignItems: "center", justifyContent: "center",
    backgroundColor: colors.primary,
    borderRadius: radii.button,
    paddingVertical: 13, marginBottom: 8,
  },
  newBtnText: { color: colors.primaryFg, fontWeight: "800", fontSize: 14 },
  viewBookingsRow: { marginBottom: 16 },
  softLinkBtn: {
    flexDirection: "row", alignItems: "center",
    paddingVertical: 8,
  },
  softLinkText: { color: colors.primary, fontWeight: "700", fontSize: 12 },
  sectionLabel: {
    fontSize: 11, color: colors.textMuted, fontWeight: "800",
    letterSpacing: 1, marginBottom: 8,
  },
  empty: { alignItems: "center", padding: 40, gap: 8 },
  emptyText: { color: colors.textMuted, fontSize: 13 },
  list: {
    backgroundColor: colors.surface,
    borderRadius: radii.lg,
    borderWidth: 1, borderColor: colors.border,
    overflow: "hidden",
  },
  row: {
    flexDirection: "row", alignItems: "center", gap: 10,
    paddingVertical: 12, paddingHorizontal: 12,
    borderBottomWidth: StyleSheet.hairlineWidth, borderBottomColor: colors.border,
  },
  iconWrap: {
    width: 40, height: 40, borderRadius: 10,
    alignItems: "center", justifyContent: "center",
  },
  rowName: { fontSize: 14, fontWeight: "700", color: colors.textMain },
  rowMeta: { fontSize: 11, color: colors.textMuted, marginTop: 2 },
  inactiveBadge: { backgroundColor: "#FEE2E2", paddingHorizontal: 6, paddingVertical: 2, borderRadius: 4 },
  inactiveBadgeText: { color: "#B91C1C", fontSize: 9, fontWeight: "800", letterSpacing: 0.3 },
  iconBtn: { padding: 8, borderRadius: 8 },

  modalBackdrop: { flex: 1, backgroundColor: "rgba(0,0,0,0.5)", justifyContent: "flex-end" },
  modalSheet: {
    backgroundColor: colors.background,
    borderTopLeftRadius: 24, borderTopRightRadius: 24,
    padding: 18, maxHeight: "88%",
  },
  modalHandle: {
    width: 40, height: 4, borderRadius: 2,
    backgroundColor: colors.border, alignSelf: "center", marginBottom: 14,
  },
  modalTitle: { fontSize: 20, fontWeight: "800", color: colors.textMain, marginBottom: 8 },
  preview: {
    backgroundColor: colors.surface, borderRadius: radii.lg,
    borderWidth: 1, borderColor: colors.border,
    alignItems: "center", padding: 18, marginBottom: 14,
  },
  previewIconWrap: { width: 60, height: 60, borderRadius: 16, alignItems: "center", justifyContent: "center", marginBottom: 8 },
  previewName: { fontSize: 14, fontWeight: "700", color: colors.textMain },
  previewHint: { fontSize: 11, color: colors.textMuted, marginTop: 2 },
  label: { fontSize: 12, fontWeight: "700", color: colors.textMuted, marginTop: 12, marginBottom: 8, letterSpacing: 0.6 },
  input: {
    backgroundColor: colors.surface, borderWidth: 1, borderColor: colors.border,
    borderRadius: 12, paddingHorizontal: 14, paddingVertical: 12,
    fontSize: 14, color: colors.textMain,
  },
  pickerGrid: { flexDirection: "row", flexWrap: "wrap", gap: 8 },
  // Icon library search + group headings (Nov-2026)
  iconSearchRow: {
    flexDirection: "row", alignItems: "center", gap: 8,
    backgroundColor: colors.surfaceMuted, borderRadius: radii.input,
    paddingHorizontal: 12, minHeight: 42, marginBottom: 4,
  },
  iconSearchInput: { flex: 1, fontSize: 13, color: colors.textMain, paddingVertical: 9 },
  iconGroupLabel: {
    fontSize: 10, fontWeight: "800", letterSpacing: 0.8,
    color: colors.textMuted, marginTop: 10, marginBottom: 6,
  },
  pickerTile: {
    width: 44, height: 44, borderRadius: 10,
    backgroundColor: colors.surface, borderWidth: 1, borderColor: colors.border,
    alignItems: "center", justifyContent: "center",
  },
  colorTile: { width: 36, height: 36, borderRadius: 18 },
  cancelBtn: {
    flex: 1, alignItems: "center", justifyContent: "center",
    paddingVertical: 12, borderRadius: radii.button,
    backgroundColor: colors.surfaceMuted,
  },
  cancelText: { color: colors.textMain, fontWeight: "700" },
  saveBtn: {
    flex: 1, alignItems: "center", justifyContent: "center",
    paddingVertical: 12, borderRadius: radii.button,
    backgroundColor: colors.primary,
  },
  saveText: { color: colors.primaryFg, fontWeight: "800" },
});
