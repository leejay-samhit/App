/**
 * Asks for the password that locks a backup file. The password is sent to the
 * server once, used to encrypt the file and never stored — so a lost file
 * can't be read, and a forgotten password can't be recovered.
 */
import React, { useState } from "react";
import { Modal, View, Text, TextInput, TouchableOpacity, StyleSheet, KeyboardAvoidingView, Platform } from "react-native";
import { colors, radii } from "./theme";

const MIN = 8;

export function BackupPasswordModal({ visible, onCancel, onSubmit }: {
  visible: boolean;
  onCancel: () => void;
  onSubmit: (password: string) => void;
}) {
  const [pw, setPw] = useState("");
  const [pw2, setPw2] = useState("");
  const tooShort = pw.length < MIN;
  const mismatch = pw2.length > 0 && pw !== pw2;
  const ok = !tooShort && pw === pw2;

  const close = () => { setPw(""); setPw2(""); onCancel(); };
  const submit = () => { const p = pw; setPw(""); setPw2(""); onSubmit(p); };

  return (
    <Modal visible={visible} transparent animationType="fade" onRequestClose={close}>
      <KeyboardAvoidingView behavior={Platform.OS === "ios" ? "padding" : undefined} style={styles.backdrop}>
        <View style={styles.sheet} testID="backup-password-modal">
          <Text style={styles.title}>Lock this backup with a password</Text>
          <Text style={styles.body}>
            The file is encrypted with this password. You will need it to restore.
            If you forget it, this backup can never be opened — write it down somewhere safe.
          </Text>
          <TextInput
            value={pw} onChangeText={setPw} secureTextEntry autoCapitalize="none" autoCorrect={false}
            placeholder={`Password (at least ${MIN} characters)`} placeholderTextColor={colors.textMuted}
            style={styles.input} testID="backup-password-input"
          />
          <TextInput
            value={pw2} onChangeText={setPw2} secureTextEntry autoCapitalize="none" autoCorrect={false}
            placeholder="Type it again" placeholderTextColor={colors.textMuted}
            style={styles.input} testID="backup-password-confirm"
          />
          {mismatch ? <Text style={styles.err}>The two passwords don&apos;t match.</Text> : null}
          <View style={styles.row}>
            <TouchableOpacity onPress={close} style={[styles.btn, styles.btnGhost]} testID="backup-password-cancel">
              <Text style={styles.btnGhostText}>Cancel</Text>
            </TouchableOpacity>
            <TouchableOpacity
              onPress={submit} disabled={!ok}
              style={[styles.btn, styles.btnPrimary, !ok && { opacity: 0.5 }]} testID="backup-password-submit"
            >
              <Text style={styles.btnPrimaryText}>Lock & prepare</Text>
            </TouchableOpacity>
          </View>
        </View>
      </KeyboardAvoidingView>
    </Modal>
  );
}

const styles = StyleSheet.create({
  backdrop: { flex: 1, backgroundColor: "rgba(0,0,0,0.45)", justifyContent: "center", padding: 20 },
  sheet: { backgroundColor: colors.surface, borderRadius: radii.card, padding: 18 },
  title: { fontSize: 16, fontWeight: "800", color: colors.textMain, marginBottom: 6 },
  body: { fontSize: 12.5, color: colors.textMuted, lineHeight: 18, marginBottom: 12 },
  input: {
    borderWidth: 1, borderColor: colors.border, borderRadius: radii.input, paddingHorizontal: 12,
    minHeight: 46, color: colors.textMain, backgroundColor: colors.surfaceMuted, marginBottom: 10,
  },
  err: { color: "#B3261E", fontSize: 12, marginBottom: 8 },
  row: { flexDirection: "row", gap: 10, marginTop: 4 },
  btn: { flex: 1, minHeight: 46, borderRadius: radii.button, alignItems: "center", justifyContent: "center" },
  btnGhost: { borderWidth: 1, borderColor: colors.border },
  btnGhostText: { color: colors.textMain, fontWeight: "700" },
  btnPrimary: { backgroundColor: colors.primary },
  btnPrimaryText: { color: "#fff", fontWeight: "800" },
});
