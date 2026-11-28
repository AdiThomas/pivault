import Ionicons from '@expo/vector-icons/Ionicons';
import * as Haptics from 'expo-haptics';
import { router } from 'expo-router';
import * as Sharing from 'expo-sharing';
import { useMemo } from 'react';
import { ActionSheetIOS, Alert, Platform, Pressable, SectionList, StyleSheet, Text, View } from 'react-native';
import { useSafeAreaInsets } from 'react-native-safe-area-context';

import { SpaceBanner } from '../components/SpaceBanner';
import { EmptyState, IconButton, ProgressBar } from '../components/ui';
import { errorMessage } from '../lib/api';
import { formatBytes } from '../lib/format';
import { colors, radius, space } from '../lib/theme';
import {
  cancel,
  clearFinished,
  pause,
  remove,
  retry,
  retryAllFailed,
  summarize,
  type Transfer,
  TUS_LABEL,
  useTransfers,
} from '../lib/transfers';

const STATUS_LABEL: Record<Transfer['status'], string> = {
  queued: 'Waiting',
  running: 'In progress',
  paused: 'Paused',
  failed: 'Failed',
  done: 'Done',
  canceled: 'Cancelled',
};

export default function Transfers() {
  const insets = useSafeAreaInsets();
  const items = useTransfers((s) => s.items);
  const summary = summarize(items);

  const sections = useMemo(() => {
    const active = items.filter((t) => t.status === 'running' || t.status === 'queued' || t.status === 'paused');
    const failed = items.filter((t) => t.status === 'failed');
    const done = items.filter((t) => t.status === 'done' || t.status === 'canceled');
    return [
      { title: 'Active', data: active },
      { title: 'Failed', data: failed },
      { title: 'Finished', data: done },
    ].filter((s) => s.data.length);
  }, [items]);

  async function openDone(t: Transfer) {
    if (t.kind !== 'download' || !t.dest_uri) return;
    try {
      await Sharing.shareAsync(t.dest_uri, { mimeType: t.mime, dialogTitle: t.name });
    } catch (e) {
      Alert.alert('Could not open', errorMessage(e));
    }
  }

  function more(t: Transfer) {
    const opts: { label: string; destructive?: boolean; run: () => void }[] = [];
    if (t.status === 'running' || t.status === 'queued') opts.push({ label: 'Pause', run: () => void pause(t.id) });
    if (t.status === 'paused' || t.status === 'failed' || t.status === 'canceled') opts.push({ label: t.status === 'paused' ? 'Resume' : 'Retry', run: () => retry(t.id) });
    if (t.status === 'done' && t.kind === 'download') opts.push({ label: 'Open / Share…', run: () => void openDone(t) });
    if (t.status !== 'done' && t.status !== 'canceled') opts.push({ label: 'Cancel', destructive: true, run: () => void cancel(t.id) });
    opts.push({ label: t.kind === 'download' && t.status === 'done' ? 'Remove from iPhone' : 'Remove from list', destructive: true, run: () => void remove(t.id) });
    if (Platform.OS === 'ios') {
      const labels = [...opts.map((o) => o.label), 'Close'];
      ActionSheetIOS.showActionSheetWithOptions(
        {
          title: t.name,
          options: labels,
          cancelButtonIndex: labels.length - 1,
          destructiveButtonIndex: opts.map((o, i) => (o.destructive ? i : -1)).filter((i) => i >= 0),
          userInterfaceStyle: 'dark',
        },
        (i) => opts[i]?.run(),
      );
    } else {
      Alert.alert(t.name, undefined, [...opts.map((o) => ({ text: o.label, onPress: o.run })), { text: 'Close', style: 'cancel' }]);
    }
  }

  return (
    <View style={[styles.screen, { paddingTop: insets.top + space(2) }]}>
      <View style={styles.header}>
        <IconButton icon="chevron-down" label="Close" onPress={() => router.back()} />
        <Text style={styles.title}>Transfers</Text>
        <View style={{ flexDirection: 'row', gap: space(2) }}>
          {summary.failed > 0 && (
            <IconButton
              icon="refresh"
              label="Retry failed"
              onPress={() => {
                Haptics.impactAsync(Haptics.ImpactFeedbackStyle.Light);
                retryAllFailed();
              }}
            />
          )}
          <IconButton
            icon="checkmark-done"
            label="Clear finished"
            onPress={() => {
              Haptics.selectionAsync();
              void clearFinished();
            }}
          />
        </View>
      </View>

      <SpaceBanner style={{ marginHorizontal: space(4), marginTop: space(3) }} />

      {summary.active > 0 && (
        <View style={styles.overall}>
          <View style={styles.overallRow}>
            <Text style={styles.overallText}>
              {summary.active} active{summary.uploads ? ` · ${summary.uploads} up` : ''}
              {summary.downloads ? ` · ${summary.downloads} down` : ''}
            </Text>
            <Text style={styles.overallPct}>{Math.round(summary.ratio * 100)}%</Text>
          </View>
          <ProgressBar value={summary.ratio} height={8} />
        </View>
      )}

      <SectionList
        sections={sections}
        keyExtractor={(t) => t.id}
        stickySectionHeadersEnabled={false}
        contentContainerStyle={{ padding: space(4), paddingBottom: insets.bottom + space(10), gap: space(2) }}
        ListEmptyComponent={
          <EmptyState
            icon="swap-vertical"
            title="No transfers"
            text="Uploads and downloads show up here with their progress. They resume if the app is closed."
          />
        }
        renderSectionHeader={({ section }) => <Text style={styles.section}>{section.title}</Text>}
        renderItem={({ item }) => <TransferRow t={item} onMore={() => more(item)} onOpen={() => void openDone(item)} />}
      />
      <Text style={[styles.footnote, { paddingBottom: insets.bottom + space(2) }]}>{TUS_LABEL}</Text>
    </View>
  );
}

function TransferRow({ t, onMore, onOpen }: { t: Transfer; onMore: () => void; onOpen: () => void }) {
  const ratio = t.size ? Math.min(1, t.bytes_done / t.size) : t.status === 'done' ? 1 : 0;
  const tint = t.status === 'failed' ? colors.danger : t.status === 'done' ? colors.good : t.status === 'paused' ? colors.warn : colors.accent;
  const icon = t.kind === 'upload' ? 'arrow-up' : 'arrow-down';
  const active = t.status === 'running' || t.status === 'queued' || t.status === 'paused';
  return (
    <Pressable style={({ pressed }) => [styles.row, pressed && { opacity: 0.85 }]} onPress={t.status === 'done' ? onOpen : onMore} onLongPress={onMore}>
      <View style={[styles.iconBox, { backgroundColor: t.status === 'failed' ? colors.dangerSoft : colors.accentSoft }]}>
        <Ionicons name={t.status === 'done' ? 'checkmark' : t.status === 'failed' ? 'alert' : icon} size={18} color={tint} />
      </View>
      <View style={{ flex: 1, gap: 4 }}>
        <Text style={styles.name} numberOfLines={1}>
          {t.name}
        </Text>
        {active && <ProgressBar value={ratio} color={tint} height={4} />}
        <Text style={[styles.meta, t.status === 'failed' && { color: colors.danger }]} numberOfLines={2}>
          {t.status === 'failed' && t.error
            ? t.error
            : `${STATUS_LABEL[t.status]} · ${active ? `${formatBytes(t.bytes_done)} of ` : ''}${formatBytes(t.size)}${t.origin === 'backup' ? ' · Backup' : ''}`}
        </Text>
      </View>
      {t.status === 'failed' || t.status === 'paused' ? (
        <Pressable
          onPress={() => {
            Haptics.impactAsync(Haptics.ImpactFeedbackStyle.Light);
            retry(t.id);
          }}
          hitSlop={10}
          style={styles.action}
          accessibilityLabel={t.status === 'paused' ? 'Resume' : 'Retry'}
        >
          <Ionicons name={t.status === 'paused' ? 'play' : 'refresh'} size={18} color={colors.text} />
        </Pressable>
      ) : active ? (
        <Pressable
          onPress={() => {
            Haptics.impactAsync(Haptics.ImpactFeedbackStyle.Light);
            void pause(t.id);
          }}
          hitSlop={10}
          style={styles.action}
          accessibilityLabel="Pause"
        >
          <Ionicons name="pause" size={18} color={colors.text} />
        </Pressable>
      ) : null}
      <Pressable onPress={onMore} hitSlop={10} style={styles.action} accessibilityLabel="More">
        <Ionicons name="ellipsis-horizontal" size={18} color={colors.textDim} />
      </Pressable>
    </Pressable>
  );
}

const styles = StyleSheet.create({
  screen: { flex: 1, backgroundColor: colors.bg },
  header: { flexDirection: 'row', alignItems: 'center', justifyContent: 'space-between', paddingHorizontal: space(4) },
  title: { color: colors.text, fontSize: 20, fontWeight: '800' },
  overall: {
    margin: space(4),
    marginBottom: 0,
    padding: space(4),
    borderRadius: radius.lg,
    backgroundColor: colors.surface,
    borderWidth: 1,
    borderColor: colors.border,
    gap: space(2),
  },
  overallRow: { flexDirection: 'row', justifyContent: 'space-between' },
  overallText: { color: colors.text, fontSize: 15, fontWeight: '600' },
  overallPct: { color: colors.accent, fontSize: 15, fontWeight: '800' },
  section: {
    color: colors.textDim,
    fontSize: 13,
    fontWeight: '700',
    letterSpacing: 0.6,
    textTransform: 'uppercase',
    marginTop: space(3),
    marginBottom: space(1),
  },
  row: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: space(3),
    backgroundColor: colors.surface,
    borderRadius: radius.md,
    padding: space(3),
  },
  iconBox: { width: 36, height: 36, borderRadius: 18, alignItems: 'center', justifyContent: 'center' },
  name: { color: colors.text, fontSize: 15, fontWeight: '600' },
  meta: { color: colors.textDim, fontSize: 12 },
  action: { width: 32, height: 32, borderRadius: 16, backgroundColor: colors.surfaceHigh, alignItems: 'center', justifyContent: 'center' },
  footnote: { color: colors.textDim, fontSize: 11, textAlign: 'center', paddingHorizontal: space(6) },
});
