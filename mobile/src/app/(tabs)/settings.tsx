import { useQuery, useQueryClient } from '@tanstack/react-query';
import { Image } from 'expo-image';
import { router } from 'expo-router';
import { Alert, Pressable, ScrollView, StyleSheet, Text, View } from 'react-native';
import { useSafeAreaInsets } from 'react-native-safe-area-context';

import { api } from '../../lib/api';
import { useAuth } from '../../lib/auth';
import { formatBytes } from '../../lib/format';
import { ledger } from '../../lib/ledger';
import { colors, radius, space } from '../../lib/theme';

export default function Settings() {
  const insets = useSafeAreaInsets();
  const qc = useQueryClient();
  const session = useAuth((s) => s.session);
  const me = useQuery({ queryKey: ['me'], queryFn: api.me });
  const stats = useQuery({ queryKey: ['stats'], queryFn: api.stats });

  const s = stats.data;
  const used = s ? s.disk_total_bytes - s.disk_free_bytes : 0;
  const ratio = s && s.disk_total_bytes ? used / s.disk_total_bytes : 0;

  function logout() {
    Alert.alert('Log out?', 'Backups stop until you log back in.', [
      { text: 'Cancel', style: 'cancel' },
      {
        text: 'Log out',
        style: 'destructive',
        onPress: async () => {
          await useAuth.getState().clear();
          ledger.clear();
          qc.clear();
          router.replace('/login');
        },
      },
    ]);
  }

  return (
    <ScrollView style={styles.screen} contentContainerStyle={{ paddingTop: insets.top + space(2), paddingBottom: 120 }}>
      <Text style={styles.title}>Settings</Text>

      <View style={styles.card}>
        <Text style={styles.label}>Storage on your Pi</Text>
        <Text style={styles.big}>
          {formatBytes(used)}
          <Text style={styles.dim}> of {s ? formatBytes(s.disk_total_bytes) : '…'}</Text>
        </Text>
        <View style={styles.track}>
          <View style={[styles.fill, { width: `${Math.max(2, ratio * 100)}%` }]} />
        </View>
        <View style={styles.statsRow}>
          <Stat n={s?.photos} label="Photos" />
          <Stat n={s?.videos} label="Videos" />
          <Stat n={s?.files} label="Files" />
        </View>
      </View>

      <View style={styles.group}>
        <Row label="Account" value={me.data?.email ?? '…'} />
        <Row label="Server" value={session?.serverUrl.replace(/^https?:\/\//, '') ?? ''} />
        <Pressable
          onPress={async () => {
            await Image.clearDiskCache();
            Alert.alert('Thumbnail cache cleared');
          }}
        >
          <Row label="Clear thumbnail cache" />
        </Pressable>
        <Pressable onPress={logout}>
          <Row label="Log out" danger />
        </Pressable>
      </View>
    </ScrollView>
  );
}

function Stat({ n, label }: { n?: number; label: string }) {
  return (
    <View style={{ flex: 1 }}>
      <Text style={styles.statN}>{n?.toLocaleString() ?? '–'}</Text>
      <Text style={styles.statLabel}>{label}</Text>
    </View>
  );
}

function Row({ label, value, danger }: { label: string; value?: string; danger?: boolean }) {
  return (
    <View style={styles.row}>
      <Text style={[styles.rowLabel, danger && { color: colors.danger }]}>{label}</Text>
      {value !== undefined && (
        <Text style={styles.rowValue} numberOfLines={1}>
          {value}
        </Text>
      )}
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
  label: { color: colors.textDim, fontSize: 14 },
  big: { color: colors.text, fontSize: 30, fontWeight: '800' },
  dim: { color: colors.textDim, fontSize: 18, fontWeight: '600' },
  track: { height: 10, borderRadius: 5, backgroundColor: colors.surfaceHigh, overflow: 'hidden' },
  fill: { height: '100%', backgroundColor: colors.accent, borderRadius: 5 },
  statsRow: { flexDirection: 'row', marginTop: space(3) },
  statN: { color: colors.text, fontSize: 20, fontWeight: '700' },
  statLabel: { color: colors.textDim, fontSize: 13 },
  group: {
    marginTop: space(6),
    marginHorizontal: space(4),
    backgroundColor: colors.surface,
    borderRadius: radius.lg,
    overflow: 'hidden',
  },
  row: {
    flexDirection: 'row',
    justifyContent: 'space-between',
    alignItems: 'center',
    padding: space(4),
    gap: space(4),
    borderBottomWidth: StyleSheet.hairlineWidth,
    borderBottomColor: colors.border,
  },
  rowLabel: { color: colors.text, fontSize: 16 },
  rowValue: { color: colors.textDim, fontSize: 15, flexShrink: 1 },
});
