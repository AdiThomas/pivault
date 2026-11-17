import Ionicons from '@expo/vector-icons/Ionicons';
import { FlashList } from '@shopify/flash-list';
import * as Haptics from 'expo-haptics';
import { router } from 'expo-router';
import { useCallback, useMemo, useState } from 'react';
import { ActivityIndicator, Pressable, RefreshControl, StyleSheet, Text, useWindowDimensions, View } from 'react-native';
import { useSafeAreaInsets } from 'react-native-safe-area-context';

import { Thumb } from '../../components/Thumb';
import { monthLabel } from '../../lib/format';
import { useTimeline } from '../../lib/queries';
import { colors, space } from '../../lib/theme';
import type { Asset } from '../../lib/types';

type Row = { type: 'header'; key: string; label: string; count: number } | { type: 'asset'; key: string; asset: Asset };

const COLUMN_STEPS = [3, 4, 5, 2];

export default function Photos() {
  const insets = useSafeAreaInsets();
  const { width } = useWindowDimensions();
  const [cols, setCols] = useState(3);
  const q = useTimeline();

  const assets = useMemo(() => q.data?.pages.flatMap((p) => p.items) ?? [], [q.data]);

  // Group into month sections: a header row spans the full width.
  const rows = useMemo(() => {
    const out: Row[] = [];
    let current = '';
    let header: Extract<Row, { type: 'header' }> | null = null;
    for (const a of assets) {
      const label = monthLabel(a.sort_at);
      if (label !== current) {
        current = label;
        header = { type: 'header', key: `h-${label}`, label, count: 0 };
        out.push(header);
      }
      header!.count++;
      out.push({ type: 'asset', key: a.id, asset: a });
    }
    return out;
  }, [assets]);

  const size = width / cols;
  const open = useCallback((a: Asset) => router.push(`/asset/${a.id}`), []);

  function cycleColumns() {
    Haptics.selectionAsync();
    setCols((c) => COLUMN_STEPS[(COLUMN_STEPS.indexOf(c) + 1) % COLUMN_STEPS.length]);
  }

  return (
    <View style={styles.screen}>
      <View style={[styles.header, { paddingTop: insets.top + space(2) }]}>
        <View>
          <Text style={styles.title}>Photos</Text>
          <Text style={styles.subtitle}>{assets.length ? `${assets.length}${q.hasNextPage ? '+' : ''} items` : ' '}</Text>
        </View>
        <Pressable onPress={cycleColumns} hitSlop={12} style={styles.iconButton}>
          <Ionicons name="grid-outline" size={20} color={colors.text} />
        </Pressable>
      </View>

      {q.isLoading ? (
        <ActivityIndicator style={{ marginTop: 80 }} color={colors.accent} />
      ) : q.isError ? (
        <Text style={styles.empty}>Can't reach your PiVault. Is Tailscale on?</Text>
      ) : rows.length === 0 ? (
        <Text style={styles.empty}>No photos yet. Open the Backup tab to start.</Text>
      ) : (
        <FlashList
          data={rows}
          key={cols}
          numColumns={cols}
          keyExtractor={(r) => r.key}
          getItemType={(r) => r.type}
          overrideItemLayout={(layout, item, _i, maxColumns) => {
            if (item.type === 'header') layout.span = maxColumns;
          }}
          renderItem={({ item }) =>
            item.type === 'header' ? (
              <View style={styles.section}>
                <Text style={styles.sectionTitle}>{item.label}</Text>
                <Text style={styles.sectionCount}>{item.count}</Text>
              </View>
            ) : (
              <Thumb asset={item.asset} size={size} onPress={open} />
            )
          }
          onEndReached={() => q.hasNextPage && !q.isFetchingNextPage && q.fetchNextPage()}
          onEndReachedThreshold={1.5}
          refreshControl={
            <RefreshControl refreshing={q.isRefetching} onRefresh={() => {
                void q.refetch();
              }} tintColor={colors.accent} />
          }
          contentContainerStyle={{ paddingBottom: insets.bottom + 90 }}
          ListFooterComponent={q.isFetchingNextPage ? <ActivityIndicator style={{ margin: 24 }} /> : null}
        />
      )}
    </View>
  );
}

const styles = StyleSheet.create({
  screen: { flex: 1, backgroundColor: colors.bg },
  header: {
    flexDirection: 'row',
    alignItems: 'flex-end',
    justifyContent: 'space-between',
    paddingHorizontal: space(4),
    paddingBottom: space(3),
  },
  title: { color: colors.text, fontSize: 34, fontWeight: '800' },
  subtitle: { color: colors.textDim, fontSize: 14, marginTop: 2 },
  iconButton: {
    width: 38,
    height: 38,
    borderRadius: 19,
    backgroundColor: colors.surfaceHigh,
    alignItems: 'center',
    justifyContent: 'center',
  },
  section: {
    flexDirection: 'row',
    alignItems: 'baseline',
    justifyContent: 'space-between',
    paddingHorizontal: space(4),
    paddingTop: space(5),
    paddingBottom: space(2),
  },
  sectionTitle: { color: colors.text, fontSize: 18, fontWeight: '700' },
  sectionCount: { color: colors.textDim, fontSize: 13 },
  empty: { color: colors.textDim, textAlign: 'center', marginTop: 80, paddingHorizontal: space(8), fontSize: 15 },
});
