import { FlashList } from '@shopify/flash-list';
import * as Haptics from 'expo-haptics';
import { type ReactElement, useMemo } from 'react';
import { ActivityIndicator, RefreshControl, StyleSheet, Text, useWindowDimensions, View } from 'react-native';
import { Gesture, GestureDetector } from 'react-native-gesture-handler';

import { monthLabel } from '../lib/format';
import { colors, space } from '../lib/theme';
import type { Asset } from '../lib/types';
import { Thumb } from './Thumb';

type Row =
  | { type: 'header'; key: string; label: string; count: number }
  | { type: 'asset'; key: string; asset: Asset };

export const COLUMN_STEPS = [2, 3, 4, 5, 7];

export function nextColumns(cols: number, dir: 1 | -1): number {
  const i = COLUMN_STEPS.indexOf(cols);
  const j = Math.min(COLUMN_STEPS.length - 1, Math.max(0, (i < 0 ? 1 : i) + dir));
  return COLUMN_STEPS[j];
}

/**
 * Photo grid on FlashList. Pinch out for bigger thumbnails, pinch in for more columns
 * (react-native-gesture-handler, which ships in Expo Go; callbacks run on the JS thread,
 * so no reanimated is needed). Optional month headers span the full width.
 */
export function AssetGrid(props: {
  assets: Asset[];
  cols: number;
  onColsChange?: (cols: number) => void;
  sectioned?: boolean;
  dateOf?: (a: Asset) => string;
  selecting?: boolean;
  selected?: Set<string>;
  onPress: (a: Asset) => void;
  onLongPress?: (a: Asset) => void;
  onEndReached?: () => void;
  loadingMore?: boolean;
  refreshing?: boolean;
  onRefresh?: () => void;
  header?: ReactElement | null;
  bottomInset?: number;
}) {
  const { width } = useWindowDimensions();
  const size = width / props.cols;
  const dateOf = props.dateOf ?? ((a: Asset) => a.sort_at);

  const rows = useMemo(() => {
    const out: Row[] = [];
    if (!props.sectioned) {
      for (const a of props.assets) out.push({ type: 'asset', key: a.id, asset: a });
      return out;
    }
    let current = '';
    let header: Extract<Row, { type: 'header' }> | null = null;
    for (const a of props.assets) {
      const label = monthLabel(dateOf(a));
      if (label !== current || !header) {
        current = label;
        header = { type: 'header', key: `h-${label}`, label, count: 0 };
        out.push(header);
      }
      header.count++;
      out.push({ type: 'asset', key: a.id, asset: a });
    }
    return out;
  }, [props.assets, props.sectioned]);

  const { onColsChange, cols } = props;
  const pinch = useMemo(
    () =>
      Gesture.Pinch()
        .runOnJS(true)
        .onEnd((e) => {
          if (!onColsChange) return;
          const next = e.scale > 1.15 ? nextColumns(cols, -1) : e.scale < 0.87 ? nextColumns(cols, 1) : cols;
          if (next !== cols) {
            Haptics.selectionAsync();
            onColsChange(next);
          }
        }),
    [cols, onColsChange],
  );

  const list = (
    <View style={{ flex: 1 }} collapsable={false}>
      <FlashList
        data={rows}
        key={props.cols}
        numColumns={props.cols}
        keyExtractor={(r) => r.key}
        getItemType={(r) => r.type}
        extraData={`${props.selecting ? 1 : 0}-${props.selected?.size ?? 0}-${size}`}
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
            <Thumb
              asset={item.asset}
              size={size}
              onPress={props.onPress}
              onLongPress={props.onLongPress}
              selecting={props.selecting}
              selected={props.selected?.has(item.asset.id)}
            />
          )
        }
        onEndReached={props.onEndReached}
        onEndReachedThreshold={1.5}
        refreshControl={
          props.onRefresh ? (
            <RefreshControl refreshing={!!props.refreshing} onRefresh={props.onRefresh} tintColor={colors.accent} />
          ) : undefined
        }
        ListHeaderComponent={props.header ?? null}
        contentContainerStyle={{ paddingBottom: props.bottomInset ?? 90 }}
        ListFooterComponent={props.loadingMore ? <ActivityIndicator style={{ margin: 24 }} color={colors.accent} /> : null}
      />
    </View>
  );

  return props.onColsChange ? <GestureDetector gesture={pinch}>{list}</GestureDetector> : list;
}

const styles = StyleSheet.create({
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
});
