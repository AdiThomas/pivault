import Ionicons from '@expo/vector-icons/Ionicons';
import { useInfiniteQuery, useQueryClient } from '@tanstack/react-query';
import * as Haptics from 'expo-haptics';
import { router } from 'expo-router';
import { useMemo, useState } from 'react';
import { ActivityIndicator, Alert, FlatList, Pressable, RefreshControl, StyleSheet, Text, View } from 'react-native';
import { useSafeAreaInsets } from 'react-native-safe-area-context';

import { SelectionBar } from '../components/SelectionBar';
import { EmptyState, IconButton, SkeletonRows } from '../components/ui';
import { bulkWithFeedback, confirm, invalidateAssets } from '../lib/actions';
import { api, errorMessage } from '../lib/api';
import { formatBytes } from '../lib/format';
import { colors, radius, space } from '../lib/theme';
import type { AssetWithTrash } from '../lib/types';
import { AssetImage } from '../components/AssetImage';

const RETENTION_DAYS = 30;

function daysLeft(deletedAt: string | null | undefined): number | null {
  if (!deletedAt) return null;
  const ms = new Date(deletedAt).getTime() + RETENTION_DAYS * 86_400_000 - Date.now();
  return Math.max(0, Math.ceil(ms / 86_400_000));
}

export default function Trash() {
  const insets = useSafeAreaInsets();
  const qc = useQueryClient();
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [busy, setBusy] = useState<string | null>(null);

  const q = useInfiniteQuery({
    queryKey: ['trash'],
    queryFn: ({ pageParam }) => api.trash(pageParam),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor,
  });
  const items = useMemo(() => (q.data?.pages.flatMap((p) => p.items) ?? []) as AssetWithTrash[], [q.data]);
  const selecting = selected.size > 0;

  function toggle(id: string) {
    Haptics.selectionAsync();
    setSelected((s) => {
      const n = new Set(s);
      if (n.has(id)) n.delete(id);
      else n.add(id);
      return n;
    });
  }

  async function act(action: 'restore' | 'purge', ids: string[], label: string) {
    setBusy(label);
    try {
      if (await bulkWithFeedback(action, ids)) {
        setSelected(new Set());
        invalidateAssets(qc);
      }
    } finally {
      setBusy(null);
    }
  }

  async function purgeSelected() {
    const n = selected.size;
    if (await confirm(`Delete ${n} item${n > 1 ? 's' : ''} forever?`, 'This removes the files from your Pi. It can’t be undone.', 'Delete forever')) {
      await act('purge', [...selected], 'Deleting…');
    }
  }

  async function emptyTrash() {
    Haptics.notificationAsync(Haptics.NotificationFeedbackType.Warning);
    if (!(await confirm('Empty Trash?', 'Everything in the Trash is deleted from your Pi forever.', 'Empty Trash'))) return;
    setBusy('Emptying Trash…');
    try {
      // The list is paged: collect every id first, then purge in server-sized batches.
      const ids: string[] = [];
      let cursor: string | null = null;
      do {
        const page = await api.trash(cursor);
        ids.push(...page.items.map((a) => a.id));
        cursor = page.next_cursor;
      } while (cursor);
      if (ids.length) await act('purge', ids, 'Emptying Trash…');
    } catch (e) {
      Haptics.notificationAsync(Haptics.NotificationFeedbackType.Error);
      Alert.alert('Could not empty Trash', errorMessage(e));
    } finally {
      setBusy(null);
    }
  }

  return (
    <View style={[styles.screen, { paddingTop: insets.top + space(2) }]}>
      <View style={styles.header}>
        <IconButton icon="chevron-back" label="Back" onPress={() => router.back()} />
        <Text style={styles.title}>{selecting ? `${selected.size} selected` : 'Trash'}</Text>
        {selecting ? (
          <Pressable onPress={() => setSelected(new Set())} hitSlop={10}>
            <Text style={styles.link}>Cancel</Text>
          </Pressable>
        ) : (
          <Pressable onPress={() => void emptyTrash()} disabled={!items.length || !!busy} hitSlop={10}>
            <Text style={[styles.link, { color: items.length ? colors.danger : colors.border }]}>Empty</Text>
          </Pressable>
        )}
      </View>
      <Text style={styles.hint}>Items are deleted forever {RETENTION_DAYS} days after they were moved here. Tap to select.</Text>

      {busy && (
        <View style={styles.busy}>
          <ActivityIndicator color={colors.accent} />
          <Text style={styles.busyText}>{busy}</Text>
        </View>
      )}

      {q.isLoading ? (
        <SkeletonRows count={8} />
      ) : q.isError && !items.length ? (
        <EmptyState
          icon="cloud-offline-outline"
          tone="error"
          title="Couldn't load the Trash"
          text={errorMessage(q.error)}
          action={{ label: 'Try again', onPress: () => void q.refetch() }}
        />
      ) : (
        <FlatList
          data={items}
          keyExtractor={(a) => a.id}
          contentContainerStyle={{ padding: space(4), gap: space(2), paddingBottom: insets.bottom + 120 }}
          refreshControl={<RefreshControl refreshing={q.isRefetching && !q.isFetchingNextPage} onRefresh={() => void q.refetch()} tintColor={colors.accent} />}
          onEndReached={() => q.hasNextPage && !q.isFetchingNextPage && void q.fetchNextPage()}
          ListEmptyComponent={<EmptyState icon="trash-outline" title="Trash is empty" text="Deleted photos and files wait here for 30 days." />}
          ListFooterComponent={q.isFetchingNextPage ? <ActivityIndicator color={colors.accent} style={{ margin: 16 }} /> : undefined}
          renderItem={({ item }) => {
            const on = selected.has(item.id);
            const left = daysLeft(item.deleted_at);
            return (
              <Pressable onPress={() => toggle(item.id)} style={({ pressed }) => [styles.row, on && styles.rowOn, pressed && { opacity: 0.85 }]}>
                <View style={[styles.check, on && styles.checkOn]}>{on && <Ionicons name="checkmark" size={14} color="#fff" />}</View>
                <View style={styles.thumb}>
                  <Ionicons
                    name={item.kind === 'photo' ? 'image-outline' : item.kind === 'video' ? 'film-outline' : 'document-outline'}
                    size={22}
                    color={colors.textDim}
                  />
                  {item.kind !== 'file' && item.status === 'ready' && (
                    <AssetImage asset={item} style={StyleSheet.absoluteFill} contentFit="cover" cachePolicy="disk" recyclingKey={item.id} />
                  )}
                </View>
                <View style={{ flex: 1 }}>
                  <Text style={styles.name} numberOfLines={1}>
                    {item.original_name}
                  </Text>
                  <Text style={styles.meta}>
                    {formatBytes(item.size_bytes)}
                    {left !== null ? ` · ${left === 0 ? 'deleted soon' : `${left} day${left === 1 ? '' : 's'} left`}` : ''}
                  </Text>
                </View>
              </Pressable>
            );
          }}
        />
      )}

      {selecting && (
        <SelectionBar
          inTabs={false}
          actions={[
            {
              icon: 'checkmark-done-outline',
              label: selected.size === items.length ? 'None' : 'All',
              onPress: () => {
                Haptics.selectionAsync();
                setSelected(selected.size === items.length ? new Set() : new Set(items.map((a) => a.id)));
              },
            },
            { icon: 'arrow-undo-outline', label: 'Restore', onPress: () => void act('restore', [...selected], 'Restoring…') },
            { icon: 'trash-outline', label: 'Delete forever', destructive: true, onPress: () => void purgeSelected() },
          ]}
        />
      )}
    </View>
  );
}

const styles = StyleSheet.create({
  screen: { flex: 1, backgroundColor: colors.bg },
  header: { flexDirection: 'row', alignItems: 'center', justifyContent: 'space-between', paddingHorizontal: space(4) },
  title: { color: colors.text, fontSize: 20, fontWeight: '800' },
  link: { color: colors.accent, fontSize: 16, fontWeight: '600' },
  hint: { color: colors.textDim, fontSize: 13, paddingHorizontal: space(4), paddingTop: space(3) },
  busy: { flexDirection: 'row', gap: space(2), alignItems: 'center', paddingHorizontal: space(4), paddingTop: space(2) },
  busyText: { color: colors.textDim },
  row: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: space(3),
    backgroundColor: colors.surface,
    borderRadius: radius.md,
    padding: space(3),
    borderWidth: 1,
    borderColor: 'transparent',
  },
  rowOn: { borderColor: colors.accent, backgroundColor: colors.accentSoft },
  check: { width: 22, height: 22, borderRadius: 11, borderWidth: 1.5, borderColor: colors.textDim, alignItems: 'center', justifyContent: 'center' },
  checkOn: { backgroundColor: colors.accent, borderColor: colors.accent },
  thumb: {
    width: 48,
    height: 48,
    borderRadius: radius.sm,
    backgroundColor: colors.surfaceHigh,
    alignItems: 'center',
    justifyContent: 'center',
    overflow: 'hidden',
  },
  name: { color: colors.text, fontSize: 15, fontWeight: '600' },
  meta: { color: colors.textDim, fontSize: 12, marginTop: 2 },
});
