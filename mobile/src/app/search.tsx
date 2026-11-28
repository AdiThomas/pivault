import Ionicons from '@expo/vector-icons/Ionicons';
import { useInfiniteQuery } from '@tanstack/react-query';
import * as Haptics from 'expo-haptics';
import { router } from 'expo-router';
import { useEffect, useMemo, useState } from 'react';
import { Alert, Pressable, ScrollView, StyleSheet, Text, TextInput, useWindowDimensions, View } from 'react-native';
import { useSafeAreaInsets } from 'react-native-safe-area-context';

import { AssetGrid } from '../components/AssetGrid';
import { Chip, EmptyState, SkeletonGrid } from '../components/ui';
import { shareAsset } from '../lib/actions';
import { api, errorMessage } from '../lib/api';
import { colors, radius, space } from '../lib/theme';
import type { Asset, AssetKind } from '../lib/types';
import { setViewerList } from '../lib/viewer';

type Range = { id: string; label: string; from?: () => Date; to?: () => Date };

const DAY = 86_400_000;
const thisYear = new Date().getFullYear();
const RANGES: Range[] = [
  { id: 'any', label: 'Any time' },
  { id: '7d', label: 'Last 7 days', from: () => new Date(Date.now() - 7 * DAY) },
  { id: '30d', label: 'Last 30 days', from: () => new Date(Date.now() - 30 * DAY) },
  { id: '12m', label: 'Last year', from: () => new Date(Date.now() - 365 * DAY) },
  ...Array.from({ length: 12 }, (_, i) => {
    const y = thisYear - i;
    return {
      id: `y${y}`,
      label: String(y),
      from: () => new Date(y, 0, 1),
      to: () => new Date(y, 11, 31, 23, 59, 59),
    };
  }),
];

const KINDS: { id: AssetKind | 'all'; label: string; icon: 'apps' | 'image' | 'videocam' | 'document' }[] = [
  { id: 'all', label: 'All', icon: 'apps' },
  { id: 'photo', label: 'Photos', icon: 'image' },
  { id: 'video', label: 'Videos', icon: 'videocam' },
  { id: 'file', label: 'Files', icon: 'document' },
];

function useDebounced<T>(value: T, ms: number): T {
  const [v, setV] = useState(value);
  useEffect(() => {
    const t = setTimeout(() => setV(value), ms);
    return () => clearTimeout(t);
  }, [value, ms]);
  return v;
}

export default function Search() {
  const insets = useSafeAreaInsets();
  const { width } = useWindowDimensions();
  const [text, setText] = useState('');
  const [range, setRange] = useState<Range>(RANGES[0]);
  const [kind, setKind] = useState<AssetKind | 'all'>('all');
  const q = useDebounced(text.trim(), 350);

  const params = useMemo(
    () => ({
      q: q || undefined,
      from: range.from?.().toISOString(),
      to: range.to?.().toISOString(),
      kind: kind === 'all' ? undefined : kind,
    }),
    // Ranges are relative to "now": recompute only when the choice changes.
    [q, range, kind],
  );
  const hasFilter = !!(params.q || params.from || params.to || params.kind);

  const results = useInfiniteQuery({
    queryKey: ['search', params],
    queryFn: ({ pageParam }) => api.search({ ...params, cursor: pageParam }),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor,
    enabled: hasFilter,
  });
  const assets = useMemo(() => results.data?.pages.flatMap((p) => p.items) ?? [], [results.data]);

  function open(a: Asset) {
    if (a.kind === 'file' || a.status !== 'ready') {
      shareAsset(a).catch((e: unknown) => Alert.alert('Could not open', errorMessage(e)));
      return;
    }
    setViewerList(assets);
    router.push(`/asset/${a.id}`);
  }

  return (
    <View style={[styles.screen, { paddingTop: insets.top + space(2) }]}>
      <View style={styles.searchRow}>
        <View style={styles.inputWrap}>
          <Ionicons name="search" size={18} color={colors.textDim} />
          <TextInput
            style={styles.input}
            value={text}
            onChangeText={setText}
            placeholder="Search by file name"
            placeholderTextColor={colors.textDim}
            autoFocus
            autoCapitalize="none"
            autoCorrect={false}
            returnKeyType="search"
            clearButtonMode="while-editing"
          />
        </View>
        <Pressable onPress={() => router.back()} hitSlop={10}>
          <Text style={styles.cancel}>Cancel</Text>
        </Pressable>
      </View>

      <ScrollView horizontal showsHorizontalScrollIndicator={false} style={{ flexGrow: 0 }} contentContainerStyle={styles.chips}>
        {KINDS.map((k) => (
          <Chip
            key={k.id}
            label={k.label}
            icon={k.icon}
            active={kind === k.id}
            onPress={() => {
              Haptics.selectionAsync();
              setKind(k.id);
            }}
          />
        ))}
      </ScrollView>
      <ScrollView horizontal showsHorizontalScrollIndicator={false} style={{ flexGrow: 0 }} contentContainerStyle={styles.chips}>
        {RANGES.map((r) => (
          <Chip
            key={r.id}
            label={r.label}
            icon={r.id === 'any' ? 'calendar-outline' : undefined}
            active={range.id === r.id}
            onPress={() => {
              Haptics.selectionAsync();
              setRange(r);
            }}
          />
        ))}
      </ScrollView>

      <View style={{ flex: 1 }}>
        {!hasFilter ? (
          <EmptyState icon="search" title="Find anything" text="Type part of a file name, or pick a type or a date range." />
        ) : results.isLoading ? (
          <SkeletonGrid size={width / 4} cols={4} rows={5} />
        ) : results.isError ? (
          <EmptyState
            icon="cloud-offline-outline"
            tone="error"
            title="Search failed"
            text={errorMessage(results.error)}
            action={{ label: 'Try again', onPress: () => void results.refetch() }}
          />
        ) : assets.length === 0 ? (
          <EmptyState icon="sad-outline" title="No matches" text="Try a shorter name or a wider date range." />
        ) : (
          <>
            <Text style={styles.count}>
              {assets.length}
              {results.hasNextPage ? '+' : ''} result{assets.length === 1 ? '' : 's'}
            </Text>
            <AssetGrid
              assets={assets}
              cols={4}
              sectioned
              onPress={open}
              onEndReached={() => results.hasNextPage && !results.isFetchingNextPage && void results.fetchNextPage()}
              loadingMore={results.isFetchingNextPage}
              bottomInset={insets.bottom + 40}
            />
          </>
        )}
      </View>
    </View>
  );
}

const styles = StyleSheet.create({
  screen: { flex: 1, backgroundColor: colors.bg },
  searchRow: { flexDirection: 'row', alignItems: 'center', gap: space(3), paddingHorizontal: space(4) },
  inputWrap: {
    flex: 1,
    flexDirection: 'row',
    alignItems: 'center',
    gap: space(2),
    backgroundColor: colors.surface,
    borderRadius: radius.md,
    paddingHorizontal: space(3),
    borderWidth: 1,
    borderColor: colors.border,
  },
  input: { flex: 1, color: colors.text, fontSize: 16, paddingVertical: space(3) },
  cancel: { color: colors.accent, fontSize: 16 },
  chips: { gap: space(2), paddingHorizontal: space(4), paddingTop: space(3) },
  count: { color: colors.textDim, fontSize: 13, paddingHorizontal: space(4), paddingTop: space(3) },
});
