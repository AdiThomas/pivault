import Ionicons from '@expo/vector-icons/Ionicons';
import * as Haptics from 'expo-haptics';
import * as MediaLibrary from 'expo-media-library/legacy';
import { router } from 'expo-router';
import { useCallback, useEffect, useState } from 'react';
import { Pressable, ScrollView, StyleSheet, Switch, Text, View } from 'react-native';
import { useSafeAreaInsets } from 'react-native-safe-area-context';

import { SpaceBanner } from '../../components/SpaceBanner';
import { runBackup, startBackup, syncBackgroundRegistration, useBackup } from '../../lib/backup';
import { type BackupSettings, getSettings, ledger, setSettings } from '../../lib/ledger';
import { clearOutOfSpace } from '../../lib/space';
import { colors, radius, space } from '../../lib/theme';
import { useTransferSummary } from '../../lib/transfers';

function ProgressBar({ value }: { value: number }) {
  return (
    <View style={styles.barTrack}>
      <View style={[styles.barFill, { width: `${Math.min(100, Math.max(2, value * 100))}%` }]} />
    </View>
  );
}

export default function Backup() {
  const insets = useSafeAreaInsets();
  const progress = useBackup();
  const [settings, setLocal] = useState<BackupSettings>(getSettings);
  const [total, setTotal] = useState<number | null>(null);
  const [done, setDone] = useState(ledger.count());
  const [permission, requestPermission] = MediaLibrary.usePermissions();
  const transfers = useTransferSummary();

  const refreshCounts = useCallback(async () => {
    if (!permission?.granted) return;
    const page = await MediaLibrary.getAssetsAsync({
      first: 1,
      mediaType: settings.includeVideos
        ? [MediaLibrary.MediaType.photo, MediaLibrary.MediaType.video]
        : [MediaLibrary.MediaType.photo],
    });
    setTotal(page.totalCount);
    setDone(ledger.count());
  }, [permission?.granted, settings.includeVideos]);

  useEffect(() => {
    refreshCounts();
  }, [refreshCounts, progress.uploaded, progress.phase]);

  function update(patch: Partial<BackupSettings>) {
    const next = { ...settings, ...patch };
    setLocal(next);
    setSettings(next);
    Haptics.selectionAsync();
    if ('background' in patch || 'backupEnabled' in patch) syncBackgroundRegistration(next.background).catch(() => {});
  }

  function start() {
    Haptics.impactAsync(Haptics.ImpactFeedbackStyle.Medium);
    setLocal({ ...settings, backupEnabled: true });
    void startBackup();
  }

  const ratio = total ? Math.min(1, done / total) : 0;
  const statusText =
    progress.phase === 'scanning'
      ? 'Looking for new photos…'
      : progress.phase === 'uploading'
        ? `Uploading ${progress.uploaded} of ${progress.queued}`
        : progress.phase === 'error' || progress.phase === 'no-space'
          ? (progress.message ?? 'Something went wrong')
          : progress.message ?? (total !== null && done >= total ? 'Everything is backed up' : 'Ready');

  return (
    <ScrollView style={styles.screen} contentContainerStyle={{ paddingTop: insets.top + space(2), paddingBottom: 120 }}>
      <Text style={styles.title}>Backup</Text>

      <SpaceBanner style={{ marginHorizontal: space(4), marginBottom: space(4) }} />

      {!permission?.granted ? (
        <View style={styles.card}>
          <Ionicons name="images-outline" size={32} color={colors.accent} />
          <Text style={styles.cardTitle}>Allow photo access</Text>
          <Text style={styles.cardText}>PiVault needs access to your library to back it up.</Text>
          <Pressable style={styles.primary} onPress={requestPermission}>
            <Text style={styles.primaryText}>Allow access</Text>
          </Pressable>
        </View>
      ) : !settings.backupEnabled ? (
        <View style={styles.card}>
          <Ionicons name="cloud-upload-outline" size={32} color={colors.accent} />
          <Text style={styles.cardTitle}>Back up this iPhone to your Pi</Text>
          <Text style={styles.cardText}>
            {settings.includeVideos ? 'Photos and videos' : 'Photos (not videos)'} from this iPhone’s library are
            uploaded to your Pi, newest first
            {total !== null ? ` — about ${total.toLocaleString()} item${total === 1 ? '' : 's'}` : ''}. Items your Pi already
            has are skipped. {settings.wifiOnly ? 'Only on Wi-Fi. ' : 'Also over mobile data. '}
            Nothing is deleted from your iPhone. Change these options below before you start.
          </Text>
          <View style={styles.note}>
            <Ionicons name="warning-outline" size={16} color={colors.warn} />
            <Text style={styles.noteText}>
              Your Pi currently stores everything on its SD card. SD cards are small and can fail, so keep your iPhone
              copies (or iCloud) until a proper drive is set up.
            </Text>
          </View>
          <Pressable style={({ pressed }) => [styles.primary, pressed && { opacity: 0.8 }]} onPress={start}>
            <Text style={styles.primaryText}>Start backup</Text>
          </Pressable>
          <Text style={styles.settingHint}>After this, backup also runs when you open the app and in the background.</Text>
        </View>
      ) : (
        <View style={styles.card}>
          <Text style={styles.big}>
            {done.toLocaleString()}
            <Text style={styles.bigDim}> / {total?.toLocaleString() ?? '…'}</Text>
          </Text>
          <Text style={styles.cardText}>items backed up from this iPhone</Text>
          <ProgressBar value={ratio} />
          <View style={styles.statusRow}>
            <Ionicons
              name={progress.phase === 'error' || progress.phase === 'no-space' ? 'alert-circle' : progress.running ? 'sync' : 'checkmark-circle'}
              size={16}
              color={
                progress.phase === 'error' || progress.phase === 'no-space'
                  ? colors.danger
                  : progress.running
                    ? colors.accent
                    : colors.good
              }
            />
            <Text style={styles.status}>{statusText}</Text>
          </View>
          <Pressable
            style={({ pressed }) => [styles.primary, (pressed || progress.running) && { opacity: 0.6 }]}
            disabled={progress.running}
            onPress={() => {
              Haptics.impactAsync(Haptics.ImpactFeedbackStyle.Medium);
              clearOutOfSpace(); // a manual run is the user's "try again"
              void runBackup();
            }}
          >
            <Text style={styles.primaryText}>{progress.running ? 'Backing up…' : 'Back up now'}</Text>
          </Pressable>
        </View>
      )}

      <Pressable
        style={({ pressed }) => [styles.group, styles.transfersRow, pressed && { opacity: 0.8 }]}
        onPress={() => router.push('/transfers')}
      >
        <Ionicons name="swap-vertical" size={20} color={colors.accent} />
        <View style={{ flex: 1 }}>
          <Text style={styles.settingLabel}>Transfers</Text>
          <Text style={styles.settingHint}>
            {transfers.active
              ? `${transfers.active} active · ${Math.round(transfers.ratio * 100)}%`
              : transfers.failed
                ? `${transfers.failed} failed — tap to retry`
                : 'Uploads, downloads and large videos'}
          </Text>
        </View>
        {transfers.failed > 0 && <View style={styles.dot} />}
        <Ionicons name="chevron-forward" size={18} color={colors.textDim} />
      </Pressable>

      <View style={styles.group}>
        {settings.backupEnabled && (
          <SettingRow
            label="Automatic backup"
            hint="Back up when you open the app and in the background."
            value={settings.backupEnabled}
            onChange={(v) => update({ backupEnabled: v })}
          />
        )}
        <SettingRow label="Wi-Fi only" value={settings.wifiOnly} onChange={(v) => update({ wifiOnly: v })} />
        <SettingRow
          label="Include videos"
          hint="Videos are large; your Pi's SD card fills up quickly."
          value={settings.includeVideos}
          onChange={(v) => update({ includeVideos: v })}
        />
        <SettingRow
          label="Background backup"
          hint="iOS decides when this runs, often overnight while charging."
          value={settings.background}
          onChange={(v) => update({ background: v })}
        />
      </View>
    </ScrollView>
  );
}

function SettingRow(props: { label: string; hint?: string; value: boolean; onChange: (v: boolean) => void }) {
  return (
    <View style={styles.settingRow}>
      <View style={{ flex: 1 }}>
        <Text style={styles.settingLabel}>{props.label}</Text>
        {props.hint && <Text style={styles.settingHint}>{props.hint}</Text>}
      </View>
      <Switch value={props.value} onValueChange={props.onChange} trackColor={{ true: colors.accent }} />
    </View>
  );
}

const styles = StyleSheet.create({
  screen: { flex: 1, backgroundColor: colors.bg },
  title: { color: colors.text, fontSize: 34, fontWeight: '800', paddingHorizontal: space(4), marginBottom: space(4) },
  card: {
    marginHorizontal: space(4),
    backgroundColor: colors.surface,
    borderRadius: radius.lg,
    padding: space(5),
    gap: space(2),
    borderWidth: 1,
    borderColor: colors.border,
  },
  cardTitle: { color: colors.text, fontSize: 20, fontWeight: '700' },
  cardText: { color: colors.textDim, fontSize: 15 },
  big: { color: colors.text, fontSize: 44, fontWeight: '800', letterSpacing: -1 },
  bigDim: { color: colors.textDim, fontSize: 24, fontWeight: '600' },
  barTrack: { height: 10, borderRadius: 5, backgroundColor: colors.surfaceHigh, overflow: 'hidden', marginTop: space(2) },
  barFill: { height: '100%', borderRadius: 5, backgroundColor: colors.accent },
  statusRow: { flexDirection: 'row', alignItems: 'center', gap: space(1.5), marginTop: space(1) },
  status: { color: colors.textDim, fontSize: 14, flex: 1 },
  primary: {
    backgroundColor: colors.accent,
    borderRadius: radius.md,
    paddingVertical: space(3.5),
    alignItems: 'center',
    marginTop: space(3),
  },
  primaryText: { color: '#fff', fontSize: 16, fontWeight: '700' },
  group: {
    marginTop: space(6),
    marginHorizontal: space(4),
    backgroundColor: colors.surface,
    borderRadius: radius.lg,
    overflow: 'hidden',
  },
  settingRow: {
    flexDirection: 'row',
    alignItems: 'center',
    padding: space(4),
    borderBottomWidth: StyleSheet.hairlineWidth,
    borderBottomColor: colors.border,
    gap: space(3),
  },
  settingLabel: { color: colors.text, fontSize: 16 },
  transfersRow: { flexDirection: 'row', alignItems: 'center', gap: space(3), padding: space(4) },
  dot: { width: 8, height: 8, borderRadius: 4, backgroundColor: colors.danger },
  settingHint: { color: colors.textDim, fontSize: 12, marginTop: 2 },
  note: {
    flexDirection: 'row',
    gap: space(2),
    alignItems: 'flex-start',
    backgroundColor: 'rgba(255, 181, 71, 0.10)',
    borderRadius: radius.md,
    padding: space(3),
    marginTop: space(1),
  },
  noteText: { color: colors.warn, fontSize: 13, flex: 1 },
});
