import { useQuery } from '@tanstack/react-query';
import * as Haptics from 'expo-haptics';
import { router, useLocalSearchParams } from 'expo-router';
import { useRef, useState } from 'react';
import { RefreshControl, ScrollView, type ScrollViewInstance, StyleSheet, Text, View } from 'react-native';
import { useSafeAreaInsets } from 'react-native-safe-area-context';

import { Chip, EmptyState, IconButton, SkeletonRows } from '../components/ui';
import { api, ApiError, errorMessage } from '../lib/api';
import { colors, mono, radius, space } from '../lib/theme';

const BUILT_IN = [
  { id: 'agent', label: 'Agent' },
  { id: 'backup', label: 'Backup' },
  { id: 'snapraid', label: 'SnapRAID' },
];
const LINE_STEPS = [100, 200, 500];

export default function PiLogs() {
  const insets = useSafeAreaInsets();
  const params = useLocalSearchParams<{ source?: string }>();
  const [source, setSource] = useState(params.source ?? 'agent');
  const [lines, setLines] = useState(200);
  const [pulling, setPulling] = useState(false);
  const scroll = useRef<ScrollViewInstance>(null);

  const containers = useQuery({ queryKey: ['pi', 'containers'], queryFn: api.pi.containers });
  const logs = useQuery({
    queryKey: ['pi', 'logs', source, lines],
    queryFn: () => api.pi.logs(source, lines),
    staleTime: 0,
  });

  const sources = [...BUILT_IN, ...(containers.data ?? []).map((c) => ({ id: c.name, label: c.name.replace(/^pivault-/, '') }))];
  const agentDown = logs.error instanceof ApiError && logs.error.status === 503;

  return (
    <View style={[styles.screen, { paddingTop: insets.top + space(2) }]}>
      <View style={styles.header}>
        <IconButton icon="chevron-back" label="Back" onPress={() => router.back()} />
        <Text style={styles.title}>Logs</Text>
        <IconButton
          icon="list-outline"
          label="Line count"
          onPress={() => {
            Haptics.selectionAsync();
            setLines((n) => LINE_STEPS[(LINE_STEPS.indexOf(n) + 1) % LINE_STEPS.length]);
          }}
        />
      </View>

      <ScrollView horizontal showsHorizontalScrollIndicator={false} contentContainerStyle={styles.chips} style={{ flexGrow: 0 }}>
        {sources.map((s) => (
          <Chip
            key={s.id}
            label={s.label}
            active={s.id === source}
            onPress={() => {
              Haptics.selectionAsync();
              setSource(s.id);
            }}
          />
        ))}
      </ScrollView>
      <Text style={styles.meta}>
        Last {lines} lines of {source}
      </Text>

      {logs.isLoading ? (
        <SkeletonRows count={10} height={16} />
      ) : logs.isError ? (
        <EmptyState
          icon={agentDown ? 'pulse-outline' : 'alert-circle-outline'}
          tone="error"
          title={agentDown ? 'Pi agent not reachable' : 'Couldn’t load logs'}
          text={agentDown ? 'Check that pivault-agent is running on the Pi.' : errorMessage(logs.error)}
          action={{ label: 'Try again', onPress: () => void logs.refetch() }}
        />
      ) : (
        <ScrollView
          ref={scroll}
          style={styles.logBox}
          contentContainerStyle={{ padding: space(3), paddingBottom: insets.bottom + space(6) }}
          onContentSizeChange={() => scroll.current?.scrollToEnd({ animated: false })}
          refreshControl={
            <RefreshControl
              refreshing={pulling}
              onRefresh={async () => {
                setPulling(true);
                await logs.refetch();
                setPulling(false);
              }}
              tintColor={colors.accent}
            />
          }
        >
          {logs.data?.lines.length ? (
            <Text selectable style={styles.log}>
              {logs.data.lines.join('\n')}
            </Text>
          ) : (
            <Text style={styles.meta}>No log lines.</Text>
          )}
        </ScrollView>
      )}
    </View>
  );
}

const styles = StyleSheet.create({
  screen: { flex: 1, backgroundColor: colors.bg },
  header: { flexDirection: 'row', alignItems: 'center', justifyContent: 'space-between', paddingHorizontal: space(4) },
  title: { color: colors.text, fontSize: 20, fontWeight: '800' },
  chips: { gap: space(2), paddingHorizontal: space(4), paddingVertical: space(3) },
  meta: { color: colors.textDim, fontSize: 12, paddingHorizontal: space(4), marginBottom: space(2) },
  logBox: {
    flex: 1,
    marginHorizontal: space(3),
    backgroundColor: '#07070A',
    borderRadius: radius.md,
    borderWidth: 1,
    borderColor: colors.border,
  },
  log: { color: '#C9C9D6', fontFamily: mono, fontSize: 11, lineHeight: 16 },
});
