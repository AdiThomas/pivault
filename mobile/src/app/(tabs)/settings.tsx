import Ionicons from '@expo/vector-icons/Ionicons';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import * as Haptics from 'expo-haptics';
import { Image } from 'expo-image';
import { router } from 'expo-router';
import { useEffect, useState } from 'react';
import { Alert, Pressable, ScrollView, StyleSheet, Switch, Text, View } from 'react-native';
import { useSafeAreaInsets } from 'react-native-safe-area-context';

import { Skeleton, type IconName } from '../../components/ui';
import { api, errorMessage, logout as apiLogout } from '../../lib/api';
import { useAuth } from '../../lib/auth';
import { formatBytes } from '../../lib/format';
import { syncBackgroundRegistration } from '../../lib/backup';
import { getSettings, ledger, setSettings } from '../../lib/ledger';
import { biometricInfo, faceIdEnabled, forgetStoredPassword, IN_EXPO_GO, setFaceIdEnabled } from '../../lib/piAuth';
import { colors, radius, space } from '../../lib/theme';
import { stopTransfers, useTransferSummary } from '../../lib/transfers';

export default function Settings() {
  const insets = useSafeAreaInsets();
  const qc = useQueryClient();
  const session = useAuth((s) => s.session);
  const me = useQuery({ queryKey: ['me'], queryFn: api.me });
  const stats = useQuery({ queryKey: ['stats'], queryFn: api.stats });

  const transfers = useTransferSummary();
  const [faceId, setFaceId] = useState(faceIdEnabled);
  const [bio, setBio] = useState<{ available: boolean; label: string } | null>(null);
  useEffect(() => {
    void biometricInfo().then(setBio);
  }, []);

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
          Haptics.notificationAsync(Haptics.NotificationFeedbackType.Warning);
          stopTransfers();
          await apiLogout(); // revokes the refresh token on the server, then clears the Keychain
          await forgetStoredPassword();
          ledger.clear();
          // The next login has to opt in to automatic backup again from the Backup tab.
          setSettings({ ...getSettings(), backupEnabled: false });
          await syncBackgroundRegistration(false).catch(() => {});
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
        {stats.isLoading ? (
          <Skeleton style={{ height: 34, width: '60%' }} />
        ) : stats.isError ? (
          <Text style={[styles.label, { color: colors.danger }]}>{errorMessage(stats.error)}</Text>
        ) : (
        <Text style={styles.big}>
          {formatBytes(used)}
          <Text style={styles.dim}> of {s ? formatBytes(s.disk_total_bytes) : '…'}</Text>
        </Text>
        )}
        <View style={styles.track}>
          <View style={[styles.fill, { width: `${Math.max(2, ratio * 100)}%` }]} />
        </View>
        {s?.low_space && (
          <View style={styles.warn}>
            <Ionicons name="warning" size={16} color={colors.warn} />
            <Text style={styles.warnText}>
              Your Pi is almost out of space
              {s.min_free_bytes ? ` (under ${formatBytes(s.min_free_bytes)} free)` : ''}. New uploads and backups are paused
              until you free some up.
            </Text>
          </View>
        )}
        <View style={styles.statsRow}>
          <Stat n={s?.photos} label="Photos" />
          <Stat n={s?.videos} label="Videos" />
          <Stat n={s?.files} label="Files" />
        </View>
      </View>

      <Text style={styles.groupTitle}>Library</Text>
      <View style={styles.group}>
        <NavRow icon="trash-outline" label="Trash" onPress={() => router.push('/trash')} />
        <NavRow
          icon="swap-vertical"
          label="Transfers"
          value={transfers.active ? `${transfers.active} active` : transfers.failed ? `${transfers.failed} failed` : undefined}
          onPress={() => router.push('/transfers')}
          last
        />
      </View>

      <Text style={styles.groupTitle}>Security</Text>
      <View style={styles.group}>
        <View style={[styles.row, { borderBottomWidth: 0 }]}>
          <Ionicons name="scan-outline" size={20} color={colors.accent} />
          <View style={{ flex: 1 }}>
            <Text style={styles.rowLabel}>{bio?.label ?? 'Face ID'} for Pi actions</Text>
            <Text style={styles.hint}>
              {IN_EXPO_GO
                ? `${bio?.label ?? 'Face ID'} isn’t available in Expo Go; reboot and shut down ask for your password each time.`
                : bio && !bio.available
                  ? `${bio.label} isn’t set up on this iPhone; reboot and shut down will ask for your password.`
                  : 'Unlocks your saved password for reboot and shut down. It stays in the iOS Keychain and can only be read after Face ID or your passcode.'}
            </Text>
          </View>
          <Switch
            value={faceId && !!bio?.available}
            disabled={!bio?.available}
            trackColor={{ true: colors.accent }}
            onValueChange={(v) => {
              Haptics.selectionAsync();
              setFaceId(v);
              void setFaceIdEnabled(v);
            }}
          />
        </View>
      </View>

      <Text style={styles.groupTitle}>Account</Text>
      <View style={styles.group}>
        <Row label="Signed in as" value={me.data?.email ?? (me.isError ? 'Unavailable' : '…')} />
        <Row label="Server" value={session?.serverUrl.replace(/^https?:\/\//, '') ?? ''} />
        <Pressable
          onPress={async () => {
            await Image.clearDiskCache();
            Haptics.notificationAsync(Haptics.NotificationFeedbackType.Success);
            Alert.alert('Thumbnail cache cleared');
          }}
        >
          <Row label="Clear thumbnail cache" />
        </Pressable>
        <Pressable onPress={logout}>
          <Row label="Log out" danger last />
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

function NavRow(props: { icon: IconName; label: string; value?: string; onPress: () => void; last?: boolean }) {
  return (
    <Pressable onPress={props.onPress} style={({ pressed }) => [styles.row, props.last && { borderBottomWidth: 0 }, pressed && { opacity: 0.7 }]}>
      <Ionicons name={props.icon} size={20} color={colors.accent} />
      <Text style={[styles.rowLabel, { flex: 1 }]}>{props.label}</Text>
      {props.value && <Text style={styles.rowValue}>{props.value}</Text>}
      <Ionicons name="chevron-forward" size={18} color={colors.textDim} />
    </Pressable>
  );
}

function Row({ label, value, danger, last }: { label: string; value?: string; danger?: boolean; last?: boolean }) {
  return (
    <View style={[styles.row, last && { borderBottomWidth: 0 }]}>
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
  warn: { flexDirection: 'row', gap: space(2), alignItems: 'flex-start', marginTop: space(2) },
  warnText: { color: colors.warn, fontSize: 13, flex: 1 },
  statN: { color: colors.text, fontSize: 20, fontWeight: '700' },
  statLabel: { color: colors.textDim, fontSize: 13 },
  groupTitle: {
    color: colors.textDim,
    fontSize: 13,
    fontWeight: '700',
    letterSpacing: 0.6,
    textTransform: 'uppercase',
    marginTop: space(6),
    marginBottom: space(2),
    marginHorizontal: space(5),
  },
  hint: { color: colors.textDim, fontSize: 12, marginTop: 2 },
  group: {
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
