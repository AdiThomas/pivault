import Ionicons from '@expo/vector-icons/Ionicons';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import * as Haptics from 'expo-haptics';
import { router, useFocusEffect } from 'expo-router';
import { useCallback, useState } from 'react';
import { ActivityIndicator, Alert, Pressable, RefreshControl, ScrollView, StyleSheet, Text, View } from 'react-native';
import { useSafeAreaInsets } from 'react-native-safe-area-context';

import { Card, EmptyState, ProgressBar, SectionTitle, Skeleton, type IconName } from '../../components/ui';
import { confirm } from '../../lib/actions';
import { api, ApiError, errorMessage } from '../../lib/api';
import { formatBytes, formatUptime, timeAgo } from '../../lib/format';
import { getConfirmToken, passwordStorageNote } from '../../lib/piAuth';
import { colors, mono, radius, space } from '../../lib/theme';
import type { PiAction, PiContainer, PiSmart, PiStatus, RunStatus } from '../../lib/types';

const POLL_MS = 5000;

function tempColor(c: number | null): string {
  if (c === null) return colors.textDim;
  if (c >= 75) return colors.danger;
  if (c >= 60) return colors.warn;
  return colors.good;
}

function usageColor(r: number): string {
  if (r >= 0.9) return colors.danger;
  if (r >= 0.75) return colors.warn;
  return colors.accent;
}

function runColor(s: RunStatus): string {
  return s === 'ok' ? colors.good : s === 'failed' ? colors.danger : s === 'running' ? colors.accent : colors.textDim;
}

function unreachable(e: unknown): 'agent' | 'missing' | null {
  if (!(e instanceof ApiError)) return null;
  if (e.status === 503 || e.status === 502 || e.status === 504) return 'agent';
  if (e.status === 404) return 'missing';
  return null;
}

export default function Pi() {
  const insets = useSafeAreaInsets();
  const qc = useQueryClient();
  const [focused, setFocused] = useState(false);
  const [busy, setBusy] = useState<string | null>(null);
  const [pulling, setPulling] = useState(false);

  // Poll only while this tab is on screen; tabs stay mounted, so mount/unmount is not enough.
  useFocusEffect(
    useCallback(() => {
      setFocused(true);
      return () => setFocused(false);
    }, []),
  );

  const status = useQuery({
    queryKey: ['pi', 'status'],
    queryFn: api.pi.status,
    refetchInterval: focused ? POLL_MS : false,
    enabled: focused,
    retry: (n, e) => !unreachable(e) && n < 1,
    staleTime: 0,
  });
  const containers = useQuery({
    queryKey: ['pi', 'containers'],
    queryFn: api.pi.containers,
    refetchInterval: focused ? POLL_MS * 3 : false,
    enabled: focused && !unreachable(status.error),
    staleTime: 0,
  });

  const down = unreachable(status.error);
  const s = status.data;

  async function run(action: PiAction, label: string, target?: string, needsToken = false) {
    setBusy(target ? `${action}:${target}` : action);
    try {
      let confirm_token: string | undefined;
      if (needsToken) {
        const token = await getConfirmToken(label);
        if (!token) return;
        confirm_token = token;
      }
      const r = await api.pi.action(action, { target, confirm_token });
      if (r.accepted) {
        Haptics.notificationAsync(Haptics.NotificationFeedbackType.Success);
        Alert.alert(label, r.detail ?? 'Started.');
      } else {
        Haptics.notificationAsync(Haptics.NotificationFeedbackType.Error);
        Alert.alert(`${label} was refused`, r.detail ?? 'The Pi did not accept the request.');
      }
      void qc.invalidateQueries({ queryKey: ['pi'] });
    } catch (e) {
      Haptics.notificationAsync(Haptics.NotificationFeedbackType.Error);
      Alert.alert(`${label} failed`, unreachable(e) === 'agent' ? 'Pi agent not reachable.' : errorMessage(e));
    } finally {
      setBusy(null);
    }
  }

  async function simpleAction(action: PiAction, label: string, message: string) {
    Haptics.impactAsync(Haptics.ImpactFeedbackStyle.Light);
    if (await confirm(label, message, 'Start', false)) await run(action, label);
  }

  async function powerAction(action: 'reboot' | 'shutdown') {
    Haptics.notificationAsync(Haptics.NotificationFeedbackType.Warning);
    const label = action === 'reboot' ? 'Reboot the Pi' : 'Shut down the Pi';
    const body =
      action === 'reboot'
        ? 'PiVault goes offline for a minute or two while the Pi restarts. Running uploads pause and resume afterwards.'
        : 'PiVault stays offline until someone power-cycles the Pi by hand.';
    const note = passwordStorageNote('Face ID');
    const ok = await confirm(
      `${label}?`,
      note ? `${body}\n\n${note}` : body,
      action === 'reboot' ? 'Reboot' : 'Shut down',
    );
    if (ok) await run(action, label, undefined, true);
  }

  function restart(c: PiContainer) {
    Haptics.impactAsync(Haptics.ImpactFeedbackStyle.Light);
    Alert.alert(`Restart ${c.name}?`, 'It will be unavailable for a few seconds.', [
      { text: 'Cancel', style: 'cancel' },
      { text: 'Restart', style: 'destructive', onPress: () => void run('restart_container', `Restart ${c.name}`, c.name) },
    ]);
  }

  return (
    <ScrollView
      style={styles.screen}
      contentContainerStyle={{ paddingTop: insets.top + space(2), paddingBottom: insets.bottom + 120, paddingHorizontal: space(4) }}
      refreshControl={
        <RefreshControl
          refreshing={pulling}
          onRefresh={async () => {
            setPulling(true);
            await Promise.allSettled([status.refetch(), containers.refetch()]);
            setPulling(false);
          }}
          tintColor={colors.accent}
        />
      }
    >
      <View style={styles.headerRow}>
        <Text style={styles.title}>Pi</Text>
        {s && (
          <View style={styles.livePill}>
            <View style={[styles.liveDot, { backgroundColor: status.isError ? colors.warn : colors.good }]} />
            <Text style={styles.liveText}>{s.tailscale.hostname ?? 'Live'}</Text>
          </View>
        )}
      </View>

      {down ? (
        <EmptyState
          icon={down === 'agent' ? 'pulse-outline' : 'construct-outline'}
          tone="error"
          title={down === 'agent' ? 'Pi agent not reachable' : 'Pi control is not set up'}
          text={
            down === 'agent'
              ? 'The PiVault server is up, but it can’t talk to the agent on the Pi. Check that pivault-agent is running.'
              : 'This server doesn’t have the /api/pi endpoints yet. Update PiVault on the Pi.'
          }
          action={{ label: 'Try again', onPress: () => void status.refetch() }}
        />
      ) : status.isLoading || (!s && !status.isError) ? (
        <LoadingPi />
      ) : !s ? (
        <EmptyState
          icon="cloud-offline-outline"
          tone="error"
          title="Couldn't load Pi status"
          text={errorMessage(status.error)}
          action={{ label: 'Try again', onPress: () => void status.refetch() }}
        />
      ) : (
        <>
          <Vitals s={s} />
          {s.throttled && (s.throttled.under_voltage || s.throttled.throttled) && (
            <View style={styles.warning}>
              <Ionicons name="flash" size={18} color={colors.warn} />
              <Text style={styles.warningText}>
                {s.throttled.under_voltage ? 'Under-voltage detected. Check the power supply.' : 'The CPU is being throttled.'}
              </Text>
            </View>
          )}

          <SectionTitle>Storage</SectionTitle>
          <Card>
            {s.disks.length === 0 ? (
              <Text style={styles.dim}>No data disks are mounted.</Text>
            ) : (
              s.disks.map((d, i) => {
                const r = d.total_bytes ? d.used_bytes / d.total_bytes : 0;
                return (
                  <View key={d.mount} style={[styles.disk, i > 0 && styles.divider]}>
                    <View style={styles.rowBetween}>
                      <Text style={styles.strong}>{d.mount}</Text>
                      <Text style={styles.dim}>
                        {formatBytes(d.used_bytes)} / {formatBytes(d.total_bytes)}
                      </Text>
                    </View>
                    <ProgressBar value={r} color={usageColor(r)} height={8} />
                    <Text style={styles.small}>
                      {d.device} · {d.fstype} · {Math.round(r * 100)}% used
                    </Text>
                  </View>
                );
              })
            )}
          </Card>

          <SectionTitle>Drive health</SectionTitle>
          <Card>
            {s.smart.length === 0 ? (
              <Text style={styles.dim}>No SMART data (smartctl found no drives).</Text>
            ) : (
              s.smart.map((d, i) => <SmartRow key={d.device} d={d} first={i === 0} />)
            )}
          </Card>

          <SectionTitle>Protection</SectionTitle>
          <Card>
            <StatusLine icon="shield-checkmark-outline" label="SnapRAID sync" at={s.snapraid.last_sync_at} status={s.snapraid.last_status} />
            <View style={styles.divider} />
            <StatusLine icon="archive-outline" label="Backup" at={s.backup.last_run_at} status={s.backup.last_status} />
            {s.job?.running && (
              <>
                <View style={styles.divider} />
                <View style={styles.inline}>
                  <ActivityIndicator color={colors.accent} size="small" />
                  <Text style={styles.strong}>
                    {s.job.running === 'run_backup' ? 'Backup' : 'SnapRAID sync'} running since {timeAgo(s.job.started_at).toLowerCase()}
                  </Text>
                </View>
              </>
            )}
          </Card>

          <SectionTitle>Network</SectionTitle>
          <Card>
            <View style={styles.inline}>
              <Ionicons name="git-network-outline" size={20} color={s.tailscale.online ? colors.good : colors.danger} />
              <View style={{ flex: 1 }}>
                <Text style={styles.strong}>Tailscale {s.tailscale.online ? 'online' : 'offline'}</Text>
                <Text style={styles.small}>
                  {[s.tailscale.hostname, s.tailscale.ip].filter(Boolean).join(' · ') || 'No tailnet details'}
                </Text>
              </View>
            </View>
          </Card>

          <SectionTitle
            right={
              <Pressable onPress={() => router.push('/pi-logs')} hitSlop={8}>
                <Text style={styles.link}>View logs</Text>
              </Pressable>
            }
          >
            Containers
          </SectionTitle>
          <Card>
            {containers.isLoading ? (
              [0, 1, 2].map((i) => <Skeleton key={i} style={{ height: 40, marginVertical: 4 }} />)
            ) : containers.isError ? (
              <Text style={styles.dim}>Couldn’t load containers: {errorMessage(containers.error)}</Text>
            ) : !containers.data?.length ? (
              <Text style={styles.dim}>No containers reported.</Text>
            ) : (
              containers.data.map((c, i) => (
                <View key={c.name} style={[styles.container, i > 0 && styles.divider]}>
                  <View style={[styles.stateDot, { backgroundColor: c.state === 'running' ? colors.good : c.state === 'restarting' ? colors.warn : colors.danger }]} />
                  <Pressable style={{ flex: 1 }} onPress={() => router.push({ pathname: '/pi-logs', params: { source: c.name } })}>
                    <Text style={styles.strong} numberOfLines={1}>
                      {c.name}
                    </Text>
                    <Text style={styles.small} numberOfLines={1}>
                      {c.status ?? c.since ?? c.state}
                    </Text>
                  </Pressable>
                  <Pressable onPress={() => restart(c)} disabled={!!busy} hitSlop={8} style={styles.smallButton}>
                    {busy === `restart_container:${c.name}` ? (
                      <ActivityIndicator color={colors.text} size="small" />
                    ) : (
                      <Ionicons name="refresh" size={16} color={colors.text} />
                    )}
                  </Pressable>
                </View>
              ))
            )}
          </Card>

          <SectionTitle>Actions</SectionTitle>
          <View style={styles.actions}>
            <ActionTile
              icon="cloud-upload-outline"
              label="Run backup now"
              busy={busy === 'run_backup'}
              disabled={!!busy || !!s.job?.running}
              onPress={() => void simpleAction('run_backup', 'Run backup', 'Start an off-site backup of your library now?')}
            />
            <ActionTile
              icon="shield-checkmark-outline"
              label="SnapRAID sync"
              busy={busy === 'snapraid_sync'}
              disabled={!!busy || !!s.job?.running}
              onPress={() => void simpleAction('snapraid_sync', 'SnapRAID sync', 'Update parity now? It can take a while and keeps the disks busy.')}
            />
            <ActionTile icon="refresh-circle-outline" label="Reboot" tone="warn" busy={busy === 'reboot'} disabled={!!busy} onPress={() => void powerAction('reboot')} />
            <ActionTile icon="power" label="Shut down" tone="danger" busy={busy === 'shutdown'} disabled={!!busy} onPress={() => void powerAction('shutdown')} />
          </View>
          <Text style={styles.footnote}>Updated {timeAgo(new Date(status.dataUpdatedAt).toISOString()).toLowerCase()} · refreshes every 5 s</Text>
        </>
      )}
    </ScrollView>
  );
}

function LoadingPi() {
  return (
    <View style={{ gap: space(3) }}>
      <View style={styles.grid}>
        {[0, 1, 2, 3].map((i) => (
          <Skeleton key={i} style={[styles.vital, { height: 96 }]} />
        ))}
      </View>
      <Skeleton style={{ height: 120, borderRadius: radius.lg }} />
      <Skeleton style={{ height: 120, borderRadius: radius.lg }} />
    </View>
  );
}

function Vitals({ s }: { s: PiStatus }) {
  const mem = s.mem_total_bytes ? s.mem_used_bytes / s.mem_total_bytes : 0;
  return (
    <View style={styles.grid}>
      <View style={styles.vital}>
        <Text style={styles.vitalLabel}>CPU</Text>
        <Text style={styles.vitalValue}>{Math.round(s.cpu_percent)}%</Text>
        <ProgressBar value={s.cpu_percent / 100} color={usageColor(s.cpu_percent / 100)} height={4} />
        <Text style={styles.small}>load {s.load_avg.map((n) => n.toFixed(2)).join(' ')}</Text>
      </View>
      <View style={styles.vital}>
        <Text style={styles.vitalLabel}>Memory</Text>
        <Text style={styles.vitalValue}>{Math.round(mem * 100)}%</Text>
        <ProgressBar value={mem} color={usageColor(mem)} height={4} />
        <Text style={styles.small}>
          {formatBytes(s.mem_used_bytes)} / {formatBytes(s.mem_total_bytes)}
        </Text>
      </View>
      <View style={styles.vital}>
        <Text style={styles.vitalLabel}>Temperature</Text>
        <Text style={[styles.vitalValue, { color: tempColor(s.temp_c) }]}>{s.temp_c === null ? '–' : `${s.temp_c.toFixed(1)}°`}</Text>
        <ProgressBar value={(s.temp_c ?? 0) / 85} color={tempColor(s.temp_c)} height={4} />
        <Text style={styles.small}>{s.temp_c === null ? 'No sensor' : s.temp_c >= 75 ? 'Hot' : s.temp_c >= 60 ? 'Warm' : 'Cool'}</Text>
      </View>
      <View style={styles.vital}>
        <Text style={styles.vitalLabel}>Uptime</Text>
        <Text style={styles.vitalValue}>{formatUptime(s.uptime_s)}</Text>
        <View style={{ height: 4 }} />
        <Text style={styles.small}>since {new Date(Date.now() - s.uptime_s * 1000).toLocaleDateString()}</Text>
      </View>
    </View>
  );
}

function SmartRow({ d, first }: { d: PiSmart; first: boolean }) {
  const color = d.health === 'PASSED' ? colors.good : d.health === 'FAILED' ? colors.danger : colors.textDim;
  const details = [
    d.temp_c !== null ? `${d.temp_c}°C` : null,
    d.power_on_hours !== null ? `${d.power_on_hours.toLocaleString()} h on` : null,
    d.percent_used !== null ? `${d.percent_used}% worn` : null,
  ].filter(Boolean);
  return (
    <View style={[styles.inline, !first && styles.divider, { paddingVertical: space(1) }]}>
      <Ionicons name="server-outline" size={20} color={color} />
      <View style={{ flex: 1 }}>
        <Text style={styles.strong} numberOfLines={1}>
          {d.model ?? d.device}
        </Text>
        <Text style={styles.small}>{[d.device, ...details].join(' · ')}</Text>
      </View>
      <View style={[styles.badge, { borderColor: color }]}>
        <Text style={[styles.badgeText, { color }]}>{d.health === 'unknown' ? 'Unknown' : d.health === 'PASSED' ? 'Healthy' : 'Failing'}</Text>
      </View>
    </View>
  );
}

function StatusLine({ icon, label, at, status }: { icon: IconName; label: string; at: string | null; status: RunStatus }) {
  return (
    <View style={styles.inline}>
      <Ionicons name={icon} size={20} color={runColor(status)} />
      <View style={{ flex: 1 }}>
        <Text style={styles.strong}>{label}</Text>
        <Text style={styles.small}>{at ? `${timeAgo(at)} · ${new Date(at).toLocaleString()}` : 'Never run'}</Text>
      </View>
      <Text style={[styles.small, { color: runColor(status), fontWeight: '700' }]}>
        {status === 'ok' ? 'OK' : status === 'failed' ? 'Failed' : status === 'running' ? 'Running' : '—'}
      </Text>
    </View>
  );
}

function ActionTile(props: {
  icon: IconName;
  label: string;
  onPress: () => void;
  busy?: boolean;
  disabled?: boolean;
  tone?: 'warn' | 'danger';
}) {
  const color = props.tone === 'danger' ? colors.danger : props.tone === 'warn' ? colors.warn : colors.accent;
  return (
    <Pressable
      onPress={props.onPress}
      disabled={props.disabled}
      style={({ pressed }) => [styles.tile, (pressed || (props.disabled && !props.busy)) && { opacity: 0.55 }]}
    >
      {props.busy ? <ActivityIndicator color={color} /> : <Ionicons name={props.icon} size={24} color={color} />}
      <Text style={[styles.tileText, props.tone && { color }]}>{props.label}</Text>
    </Pressable>
  );
}

const styles = StyleSheet.create({
  screen: { flex: 1, backgroundColor: colors.bg },
  headerRow: { flexDirection: 'row', alignItems: 'center', justifyContent: 'space-between', marginBottom: space(4) },
  title: { color: colors.text, fontSize: 34, fontWeight: '800' },
  livePill: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: space(1.5),
    backgroundColor: colors.surface,
    borderRadius: 999,
    paddingHorizontal: space(3),
    paddingVertical: space(1.5),
    borderWidth: 1,
    borderColor: colors.border,
  },
  liveDot: { width: 8, height: 8, borderRadius: 4 },
  liveText: { color: colors.text, fontSize: 13, fontWeight: '600' },
  grid: { flexDirection: 'row', flexWrap: 'wrap', gap: space(3) },
  vital: {
    flexBasis: '47%',
    flexGrow: 1,
    backgroundColor: colors.surface,
    borderRadius: radius.lg,
    padding: space(4),
    gap: space(1.5),
    borderWidth: 1,
    borderColor: colors.border,
  },
  vitalLabel: { color: colors.textDim, fontSize: 13, fontWeight: '600' },
  vitalValue: { color: colors.text, fontSize: 28, fontWeight: '800', fontVariant: ['tabular-nums'] },
  warning: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: space(2),
    marginTop: space(3),
    padding: space(3),
    borderRadius: radius.md,
    backgroundColor: 'rgba(255,181,71,0.12)',
  },
  warningText: { color: colors.warn, flex: 1, fontSize: 14, fontWeight: '600' },
  disk: { gap: space(1.5), paddingVertical: space(1) },
  divider: { borderTopWidth: StyleSheet.hairlineWidth, borderTopColor: colors.border, paddingTop: space(2.5), marginTop: space(1) },
  rowBetween: { flexDirection: 'row', justifyContent: 'space-between', alignItems: 'baseline' },
  inline: { flexDirection: 'row', alignItems: 'center', gap: space(3) },
  strong: { color: colors.text, fontSize: 15, fontWeight: '600' },
  dim: { color: colors.textDim, fontSize: 14 },
  small: { color: colors.textDim, fontSize: 12 },
  link: { color: colors.accent, fontSize: 14, fontWeight: '600' },
  badge: { borderWidth: 1, borderRadius: 999, paddingHorizontal: space(2.5), paddingVertical: 2 },
  badgeText: { fontSize: 12, fontWeight: '700' },
  container: { flexDirection: 'row', alignItems: 'center', gap: space(3), paddingVertical: space(1) },
  stateDot: { width: 10, height: 10, borderRadius: 5 },
  smallButton: { width: 34, height: 34, borderRadius: 17, backgroundColor: colors.surfaceHigh, alignItems: 'center', justifyContent: 'center' },
  actions: { flexDirection: 'row', flexWrap: 'wrap', gap: space(3) },
  tile: {
    flexBasis: '47%',
    flexGrow: 1,
    backgroundColor: colors.surface,
    borderRadius: radius.lg,
    paddingVertical: space(5),
    alignItems: 'center',
    gap: space(2),
    borderWidth: 1,
    borderColor: colors.border,
  },
  tileText: { color: colors.text, fontSize: 15, fontWeight: '700' },
  footnote: { color: colors.textDim, fontSize: 12, textAlign: 'center', marginTop: space(5), fontFamily: mono },
});
