import { useQuery, useQueryClient } from '@tanstack/react-query';
import * as Haptics from 'expo-haptics';
import { router, useFocusEffect } from 'expo-router';
import { useCallback, useMemo, useState } from 'react';
import { ActivityIndicator, Alert, Pressable, ScrollView, StyleSheet, Text, useWindowDimensions, View } from 'react-native';
import { useSafeAreaInsets } from 'react-native-safe-area-context';

import { AssetGrid, nextColumns } from '../../components/AssetGrid';
import { FolderPicker } from '../../components/FolderPicker';
import { SelectionBar } from '../../components/SelectionBar';
import { EmptyState, IconButton, SkeletonGrid } from '../../components/ui';
import { bulkWithFeedback, confirm, invalidateAssets, saveToPhotos, shareAsset } from '../../lib/actions';
import { api, errorMessage } from '../../lib/api';
import { useSelectionBarVisible } from '../../lib/chrome';
import { kv } from '../../lib/ledger';
import { useTimeline } from '../../lib/queries';
import { colors, radius, space, TAB_BAR_HEIGHT } from '../../lib/theme';
import type { Asset, YearGroup } from '../../lib/types';
import { setViewerList } from '../../lib/viewer';
import { AssetImage } from '../../components/AssetImage';

export default function Photos() {
  const insets = useSafeAreaInsets();
  const { width } = useWindowDimensions();
  const qc = useQueryClient();
  const [cols, setColsState] = useState(() => kv.get<number>('photos.cols', 3));
  const [selecting, setSelecting] = useState(false);
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [busy, setBusy] = useState<string | null>(null);
  const [moving, setMoving] = useState(false);
  const q = useTimeline();
  const otd = useQuery({ queryKey: ['on-this-day'], queryFn: api.onThisDay, staleTime: 60 * 60_000 });
  useSelectionBarVisible(selecting);

  const assets = useMemo(() => q.data?.pages.flatMap((p) => p.items) ?? [], [q.data]);
  const byId = useMemo(() => new Map(assets.map((a) => [a.id, a])), [assets]);

  const setCols = useCallback((n: number) => {
    setColsState(n);
    kv.set('photos.cols', n);
  }, []);

  useFocusEffect(
    useCallback(() => {
      return () => {
        setSelecting(false);
        setSelected(new Set());
      };
    }, []),
  );

  const open = useCallback(
    (a: Asset) => {
      if (selecting) {
        Haptics.selectionAsync();
        setSelected((s) => {
          const n = new Set(s);
          if (n.has(a.id)) n.delete(a.id);
          else n.add(a.id);
          return n;
        });
        return;
      }
      setViewerList([]);
      router.push(`/asset/${a.id}`);
    },
    [selecting],
  );

  const longPress = useCallback(
    (a: Asset) => {
      Haptics.impactAsync(Haptics.ImpactFeedbackStyle.Medium);
      if (!selecting) {
        setSelecting(true);
        setSelected(new Set([a.id]));
      } else {
        open(a);
      }
    },
    [selecting, open],
  );

  function exitSelect() {
    setSelecting(false);
    setSelected(new Set());
  }

  const chosen = [...selected].map((id) => byId.get(id)).filter((a): a is Asset => !!a);

  async function withBusy(label: string, fn: () => Promise<void>) {
    setBusy(label);
    try {
      await fn();
    } catch (e) {
      Haptics.notificationAsync(Haptics.NotificationFeedbackType.Error);
      Alert.alert('Something went wrong', errorMessage(e));
    } finally {
      setBusy(null);
    }
  }

  async function deleteSelected() {
    const n = chosen.length;
    if (!(await confirm(`Delete ${n} item${n > 1 ? 's' : ''}?`, 'They stay in the Trash for 30 days.', 'Delete'))) return;
    await withBusy('Deleting…', async () => {
      await bulkWithFeedback('delete', chosen.map((a) => a.id));
      exitSelect();
      invalidateAssets(qc);
    });
  }

  async function moveSelected(folderId: string | null, name: string) {
    setMoving(false);
    await withBusy(`Moving to ${name}…`, async () => {
      await bulkWithFeedback('move', chosen.map((a) => a.id), folderId);
      exitSelect();
      invalidateAssets(qc);
    });
  }

  function openYear(g: YearGroup) {
    if (!g.items.length) return;
    Haptics.selectionAsync();
    setViewerList(g.items);
    router.push(`/asset/${g.items[0].id}`);
  }

  const otdGroups = (otd.data ?? []).filter((g) => g.items.length);
  const header =
    otdGroups.length && !selecting ? (
      <View style={styles.otd}>
        <Text style={styles.otdTitle}>On this day</Text>
        <ScrollView horizontal showsHorizontalScrollIndicator={false} contentContainerStyle={{ gap: space(3), paddingHorizontal: space(4) }}>
          {otdGroups.map((g) => {
            const cover = g.items.find((a) => a.status === 'ready') ?? g.items[0];
            const yearsAgo = new Date().getFullYear() - g.year;
            return (
              <Pressable key={g.year} onPress={() => openYear(g)} style={({ pressed }) => [styles.otdCard, pressed && { opacity: 0.85 }]}>
                <AssetImage asset={cover} size="preview" style={StyleSheet.absoluteFill} contentFit="cover" cachePolicy="disk" />
                <View style={styles.otdShade} />
                <View style={styles.otdText}>
                  <Text style={styles.otdYears}>{yearsAgo === 1 ? '1 year ago' : `${yearsAgo} years ago`}</Text>
                  <Text style={styles.otdMeta}>
                    {g.year} · {g.items.length} item{g.items.length > 1 ? 's' : ''}
                  </Text>
                </View>
              </Pressable>
            );
          })}
        </ScrollView>
      </View>
    ) : null;

  return (
    <View style={styles.screen}>
      <View style={[styles.header, { paddingTop: insets.top + space(2) }]}>
        {selecting ? (
          <View style={styles.selectHeader}>
            <Pressable
              onPress={() => {
                Haptics.selectionAsync();
                setSelected((s) => (s.size === assets.length ? new Set() : new Set(assets.map((a) => a.id))));
              }}
              hitSlop={10}
            >
              <Text style={styles.link}>{selected.size === assets.length && assets.length ? 'Deselect all' : 'Select all'}</Text>
            </Pressable>
            <Text style={styles.selectCount}>{selected.size ? `${selected.size} selected` : 'Select items'}</Text>
            <Pressable onPress={exitSelect} hitSlop={10}>
              <Text style={[styles.link, { fontWeight: '700' }]}>Done</Text>
            </Pressable>
          </View>
        ) : (
          <View style={styles.titleRow}>
            <View style={{ flex: 1 }}>
              <Text style={styles.title}>Photos</Text>
              <Text style={styles.subtitle}>{assets.length ? `${assets.length}${q.hasNextPage ? '+' : ''} items` : ' '}</Text>
            </View>
            <IconButton icon="search" label="Search" onPress={() => router.push('/search')} />
            {assets.length > 0 && <IconButton icon="checkmark-circle-outline" label="Select" onPress={() => setSelecting(true)} />}
            <IconButton
              icon="grid-outline"
              label="Change grid size"
              onPress={() => {
                Haptics.selectionAsync();
                setCols(cols >= 7 ? 2 : nextColumns(cols, 1));
              }}
            />
          </View>
        )}
      </View>

      {busy && (
        <View style={styles.busy}>
          <ActivityIndicator color={colors.accent} />
          <Text style={styles.busyText}>{busy}</Text>
        </View>
      )}

      {q.isLoading ? (
        <SkeletonGrid size={width / cols} cols={cols} rows={8} />
      ) : q.isError && !assets.length ? (
        <EmptyState
          icon="cloud-offline-outline"
          tone="error"
          title="Can't reach your PiVault"
          text={`${errorMessage(q.error)}\nIs Tailscale on?`}
          action={{ label: 'Try again', onPress: () => void q.refetch() }}
        />
      ) : assets.length === 0 ? (
        <EmptyState
          icon="images-outline"
          title="No photos yet"
          text="Open the Backup tab to start backing up this iPhone."
          action={{ label: 'Go to Backup', onPress: () => router.push('/backup') }}
        />
      ) : (
        <AssetGrid
          assets={assets}
          cols={cols}
          onColsChange={setCols}
          sectioned
          selecting={selecting}
          selected={selected}
          onPress={open}
          onLongPress={longPress}
          onEndReached={() => q.hasNextPage && !q.isFetchingNextPage && void q.fetchNextPage()}
          loadingMore={q.isFetchingNextPage}
          refreshing={q.isRefetching && !q.isFetchingNextPage}
          onRefresh={() => {
            void q.refetch();
            void otd.refetch();
          }}
          header={header}
          bottomInset={insets.bottom + TAB_BAR_HEIGHT + (selecting ? 90 : 40)}
        />
      )}

      {selecting && (
        <SelectionBar
          actions={[
            {
              icon: 'share-outline',
              label: 'Share',
              disabled: chosen.length !== 1,
              onPress: () => void withBusy('Preparing…', () => shareAsset(chosen[0])),
            },
            {
              icon: 'download-outline',
              label: 'Save',
              disabled: !chosen.length,
              onPress: () =>
                void withBusy(`Saving ${chosen.length} to Photos…`, async () => {
                  const n = await saveToPhotos(chosen);
                  Haptics.notificationAsync(Haptics.NotificationFeedbackType.Success);
                  Alert.alert('Saved', `${n} item${n === 1 ? '' : 's'} added to your Photos library.`);
                  exitSelect();
                }),
            },
            { icon: 'folder-outline', label: 'Move', disabled: !chosen.length, onPress: () => setMoving(true) },
            { icon: 'trash-outline', label: 'Delete', destructive: true, disabled: !chosen.length, onPress: () => void deleteSelected() },
          ]}
        />
      )}

      <FolderPicker
        visible={moving}
        onClose={() => setMoving(false)}
        title={`Move ${chosen.length} item${chosen.length === 1 ? '' : 's'}`}
        onPick={(id, name) => void moveSelected(id, name)}
      />
    </View>
  );
}

const styles = StyleSheet.create({
  screen: { flex: 1, backgroundColor: colors.bg },
  header: { paddingHorizontal: space(4), paddingBottom: space(3) },
  titleRow: { flexDirection: 'row', alignItems: 'flex-end', gap: space(2) },
  selectHeader: { flexDirection: 'row', alignItems: 'center', justifyContent: 'space-between', height: 58 },
  selectCount: { color: colors.text, fontSize: 17, fontWeight: '700' },
  link: { color: colors.accent, fontSize: 16 },
  title: { color: colors.text, fontSize: 34, fontWeight: '800' },
  subtitle: { color: colors.textDim, fontSize: 14, marginTop: 2 },
  busy: { flexDirection: 'row', gap: space(2), alignItems: 'center', paddingHorizontal: space(4), paddingBottom: space(2) },
  busyText: { color: colors.textDim },
  otd: { paddingTop: space(1), paddingBottom: space(2) },
  otdTitle: { color: colors.text, fontSize: 18, fontWeight: '700', paddingHorizontal: space(4), marginBottom: space(2) },
  otdCard: { width: 200, height: 130, borderRadius: radius.lg, overflow: 'hidden', backgroundColor: colors.surface },
  otdShade: { position: 'absolute', left: 0, right: 0, bottom: 0, height: 70, backgroundColor: 'rgba(0,0,0,0.45)' },
  otdText: { position: 'absolute', left: space(3), bottom: space(3), right: space(3) },
  otdYears: { color: '#fff', fontSize: 17, fontWeight: '800' },
  otdMeta: { color: 'rgba(255,255,255,0.8)', fontSize: 12, marginTop: 2 },
});
