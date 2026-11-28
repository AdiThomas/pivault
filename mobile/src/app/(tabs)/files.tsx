import Ionicons from '@expo/vector-icons/Ionicons';
import { useInfiniteQuery, useQuery, useQueryClient } from '@tanstack/react-query';
import * as Haptics from 'expo-haptics';
import { router, useFocusEffect } from 'expo-router';
import { useCallback, useMemo, useState } from 'react';
import {
  ActionSheetIOS,
  ActivityIndicator,
  Alert,
  FlatList,
  Platform,
  Pressable,
  RefreshControl,
  ScrollView,
  StyleSheet,
  Text,
  View,
} from 'react-native';
import { useSafeAreaInsets } from 'react-native-safe-area-context';

import { FolderPicker } from '../../components/FolderPicker';
import { SelectionBar } from '../../components/SelectionBar';
import { EmptyState, IconButton, ProgressBar, SkeletonRows, type IconName } from '../../components/ui';
import {
  bulkWithFeedback,
  confirm,
  invalidateAssets,
  saveToPhotos,
  shareAsset,
  uploadFromFiles,
  uploadFromPhotos,
} from '../../lib/actions';
import { api, errorMessage } from '../../lib/api';
import { useSelectionBarVisible } from '../../lib/chrome';
import { formatBytes } from '../../lib/format';
import { colors, radius, space } from '../../lib/theme';
import { enqueueDownload, useTransfers } from '../../lib/transfers';
import type { Asset, Folder } from '../../lib/types';
import { setViewerList } from '../../lib/viewer';
import { AssetImage } from '../../components/AssetImage';

type Crumb = { id: string | null; name: string };
type Item = { type: 'folder'; key: string; folder: Folder } | { type: 'file'; key: string; asset: Asset };

const ROOT: Crumb = { id: null, name: 'Files' };

function iconFor(a: Asset): IconName {
  if (a.kind === 'photo') return 'image-outline';
  if (a.kind === 'video') return 'film-outline';
  if (a.mime === 'application/pdf') return 'document-text-outline';
  if (a.mime.startsWith('audio/')) return 'musical-notes-outline';
  if (a.mime.includes('zip') || a.mime.includes('compressed')) return 'archive-outline';
  return 'document-outline';
}

function menu(title: string, options: { label: string; destructive?: boolean; onPress: () => void }[]) {
  if (Platform.OS === 'ios') {
    const labels = [...options.map((o) => o.label), 'Cancel'];
    const destructive = options.map((o, i) => (o.destructive ? i : -1)).filter((i) => i >= 0);
    ActionSheetIOS.showActionSheetWithOptions(
      {
        title,
        options: labels,
        cancelButtonIndex: labels.length - 1,
        destructiveButtonIndex: destructive,
        userInterfaceStyle: 'dark',
      },
      (i) => options[i]?.onPress(),
    );
  } else {
    Alert.alert(title, undefined, [
      ...options.map((o) => ({ text: o.label, onPress: o.onPress, style: o.destructive ? ('destructive' as const) : ('default' as const) })),
      { text: 'Cancel', style: 'cancel' as const },
    ]);
  }
}

export default function Files() {
  const insets = useSafeAreaInsets();
  const qc = useQueryClient();
  const [path, setPath] = useState<Crumb[]>([ROOT]);
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [selecting, setSelecting] = useState(false);
  const [busy, setBusy] = useState<string | null>(null);
  const [picker, setPicker] = useState<{ itemKeys: string[] } | null>(null);
  const here = path[path.length - 1];
  useSelectionBarVisible(selecting);

  const folders = useQuery({ queryKey: ['folders', here.id], queryFn: () => api.folders(here.id) });
  const files = useInfiniteQuery({
    queryKey: ['folder-assets', here.id],
    queryFn: ({ pageParam }) => api.folderAssets(here.id, pageParam),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor,
  });
  // Server breadcrumbs keep the path right after a rename or a move made elsewhere.
  const detail = useQuery({
    queryKey: ['folder', here.id],
    queryFn: () => api.folder(here.id as string),
    enabled: here.id !== null,
  });
  const crumbs: Crumb[] = useMemo(
    () => (here.id && detail.data ? [ROOT, ...detail.data.path.map((c) => ({ id: c.id, name: c.name }))] : path),
    [here.id, detail.data, path],
  );

  const uploads = useTransfers((s) => s.items).filter(
    (t) => t.kind === 'upload' && t.origin !== 'backup' && (t.folder_id ?? null) === here.id && t.status !== 'done' && t.status !== 'canceled',
  );

  const assets = useMemo(() => files.data?.pages.flatMap((p) => p.items) ?? [], [files.data]);
  const items: Item[] = useMemo(
    () => [
      ...(folders.data ?? []).map((f) => ({ type: 'folder' as const, key: `f:${f.id}`, folder: f })),
      ...assets.map((a) => ({ type: 'file' as const, key: `a:${a.id}`, asset: a })),
    ],
    [folders.data, assets],
  );
  const byKey = useMemo(() => new Map(items.map((i) => [i.key, i])), [items]);

  useFocusEffect(
    useCallback(() => {
      return () => {
        setSelecting(false);
        setSelected(new Set());
      };
    }, []),
  );

  function refresh() {
    void qc.invalidateQueries({ queryKey: ['folders', here.id] });
    void qc.invalidateQueries({ queryKey: ['folder-assets', here.id] });
    if (here.id) void qc.invalidateQueries({ queryKey: ['folder', here.id] });
  }

  function refreshAll() {
    void qc.invalidateQueries({ queryKey: ['folders'] });
    void qc.invalidateQueries({ queryKey: ['folder'] });
    invalidateAssets(qc);
  }

  function go(next: Crumb[]) {
    exitSelect();
    setPath(next);
  }

  // ---------- selection ----------

  function exitSelect() {
    setSelecting(false);
    setSelected(new Set());
  }

  function startSelect(key: string) {
    Haptics.impactAsync(Haptics.ImpactFeedbackStyle.Medium);
    setSelecting(true);
    setSelected(new Set([key]));
  }

  function toggle(key: string) {
    Haptics.selectionAsync();
    setSelected((s) => {
      const n = new Set(s);
      if (n.has(key)) n.delete(key);
      else n.add(key);
      return n;
    });
  }

  function selectAll() {
    Haptics.selectionAsync();
    setSelected((s) => (s.size === items.length ? new Set() : new Set(items.map((i) => i.key))));
  }

  const chosen = [...selected].map((k) => byKey.get(k)).filter((i): i is Item => !!i);
  const chosenAssets = chosen.flatMap((i) => (i.type === 'file' ? [i.asset] : []));
  const chosenFolders = chosen.flatMap((i) => (i.type === 'folder' ? [i.folder] : []));

  // ---------- actions ----------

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

  function addMenu() {
    menu('Add to ' + here.name, [
      {
        label: 'Upload from Photos',
        onPress: () =>
          void withBusy('Preparing…', async () => {
            const n = await uploadFromPhotos(here.id);
            if (n) Haptics.notificationAsync(Haptics.NotificationFeedbackType.Success);
          }),
      },
      {
        label: 'Upload from Files',
        onPress: () =>
          void withBusy('Preparing…', async () => {
            const n = await uploadFromFiles(here.id);
            if (n) Haptics.notificationAsync(Haptics.NotificationFeedbackType.Success);
          }),
      },
      { label: 'New folder', onPress: newFolder },
    ]);
  }

  function newFolder() {
    Alert.prompt('New folder', `Inside “${here.name}”`, async (name) => {
      if (!name?.trim()) return;
      try {
        await api.createFolder(name.trim(), here.id);
        Haptics.notificationAsync(Haptics.NotificationFeedbackType.Success);
        refresh();
      } catch (e) {
        Alert.alert('Could not create folder', errorMessage(e));
      }
    });
  }

  function rename(item: Item) {
    const current = item.type === 'folder' ? item.folder.name : item.asset.original_name;
    Alert.prompt(
      item.type === 'folder' ? 'Rename folder' : 'Rename file',
      undefined,
      async (name) => {
        const next = name?.trim();
        if (!next || next === current) return;
        try {
          if (item.type === 'folder') await api.renameFolder(item.folder.id, next);
          else await api.renameAsset(item.asset.id, next);
          Haptics.notificationAsync(Haptics.NotificationFeedbackType.Success);
          refreshAll();
        } catch (e) {
          Alert.alert('Could not rename', errorMessage(e));
        }
      },
      'plain-text',
      current,
    );
  }

  async function deleteItems(list: Item[]) {
    const nFolders = list.filter((i) => i.type === 'folder').length;
    const nFiles = list.length - nFolders;
    const what = [nFolders && `${nFolders} folder${nFolders > 1 ? 's' : ''}`, nFiles && `${nFiles} file${nFiles > 1 ? 's' : ''}`]
      .filter(Boolean)
      .join(' and ');
    const ok = await confirm(
      `Delete ${what}?`,
      nFolders
        ? 'Folders are removed with everything inside. Their files go to the Trash for 30 days.'
        : 'Files stay in the Trash for 30 days.',
      'Delete',
    );
    if (!ok) return;
    await withBusy('Deleting…', async () => {
      const ids = list.flatMap((i) => (i.type === 'file' ? [i.asset.id] : []));
      if (ids.length) await bulkWithFeedback('delete', ids);
      for (const i of list) if (i.type === 'folder') await api.deleteFolder(i.folder.id);
      if (nFolders && !ids.length) Haptics.notificationAsync(Haptics.NotificationFeedbackType.Warning);
      exitSelect();
      refreshAll();
    });
  }

  async function moveItems(keys: string[], folderId: string | null, name: string) {
    setPicker(null);
    const list = keys.map((k) => byKey.get(k)).filter((i): i is Item => !!i);
    await withBusy(`Moving to ${name}…`, async () => {
      const ids = list.flatMap((i) => (i.type === 'file' ? [i.asset.id] : []));
      if (ids.length) await bulkWithFeedback('move', ids, folderId);
      for (const i of list) if (i.type === 'folder' && i.folder.id !== folderId) await api.moveFolder(i.folder.id, folderId);
      exitSelect();
      refreshAll();
    });
  }

  async function download(list: Asset[]) {
    for (const a of list) await enqueueDownload(a, 'files');
    Haptics.notificationAsync(Haptics.NotificationFeedbackType.Success);
    exitSelect();
  }

  function openFile(a: Asset) {
    if (a.kind !== 'file' && a.status === 'ready') {
      setViewerList(assets);
      router.push(`/asset/${a.id}`);
      return;
    }
    void withBusy(`Opening ${a.original_name}…`, () => shareAsset(a));
  }

  function itemMenu(item: Item) {
    if (item.type === 'folder') {
      menu(item.folder.name, [
        { label: 'Rename', onPress: () => rename(item) },
        { label: 'Move', onPress: () => setPicker({ itemKeys: [item.key] }) },
        { label: 'Select', onPress: () => startSelect(item.key) },
        { label: 'Delete folder', destructive: true, onPress: () => void deleteItems([item]) },
      ]);
      return;
    }
    const a = item.asset;
    menu(a.original_name, [
      { label: 'Share…', onPress: () => void withBusy(`Preparing ${a.original_name}…`, () => shareAsset(a)) },
      { label: 'Download to iPhone', onPress: () => void download([a]) },
      ...(a.kind !== 'file'
        ? [
            {
              label: 'Save to Photos',
              onPress: () =>
                void withBusy('Saving…', async () => {
                  await saveToPhotos([a]);
                  Haptics.notificationAsync(Haptics.NotificationFeedbackType.Success);
                }),
            },
          ]
        : []),
      { label: 'Rename', onPress: () => rename(item) },
      { label: 'Move', onPress: () => setPicker({ itemKeys: [item.key] }) },
      { label: 'Select', onPress: () => startSelect(item.key) },
      { label: 'Delete', destructive: true, onPress: () => void deleteItems([item]) },
    ]);
  }

  // ---------- render ----------

  const loading = folders.isLoading || files.isLoading;
  const error = folders.error ?? files.error;
  const excludeIds = picker
    ? picker.itemKeys.filter((k) => k.startsWith('f:')).map((k) => k.slice(2))
    : [];

  return (
    <View style={styles.screen}>
      <View style={[styles.header, { paddingTop: insets.top + space(2) }]}>
        {selecting ? (
          <View style={styles.selectHeader}>
            <Pressable onPress={selectAll} hitSlop={10}>
              <Text style={styles.link}>{selected.size === items.length && items.length ? 'Deselect all' : 'Select all'}</Text>
            </Pressable>
            <Text style={styles.selectCount}>{selected.size ? `${selected.size} selected` : 'Select items'}</Text>
            <Pressable onPress={exitSelect} hitSlop={10}>
              <Text style={[styles.link, { fontWeight: '700' }]}>Done</Text>
            </Pressable>
          </View>
        ) : (
          <View style={styles.titleRow}>
            <View style={{ flex: 1 }}>
              {crumbs.length > 1 && (
                <ScrollView horizontal showsHorizontalScrollIndicator={false} contentContainerStyle={styles.crumbs}>
                  {crumbs.slice(0, -1).map((c, i) => (
                    <View key={`${c.id ?? 'root'}-${i}`} style={styles.crumbWrap}>
                      {i === 0 && <Ionicons name="chevron-back" size={16} color={colors.accent} />}
                      {i > 0 && <Ionicons name="chevron-forward" size={12} color={colors.textDim} />}
                      <Pressable onPress={() => go(crumbs.slice(0, i + 1))} hitSlop={8}>
                        <Text style={styles.crumb} numberOfLines={1}>
                          {c.name}
                        </Text>
                      </Pressable>
                    </View>
                  ))}
                </ScrollView>
              )}
              <Text style={styles.title} numberOfLines={1}>
                {crumbs[crumbs.length - 1]?.name ?? here.name}
              </Text>
            </View>
            {items.length > 0 && <IconButton icon="checkmark-circle-outline" label="Select" onPress={() => setSelecting(true)} />}
            <IconButton icon="add" primary size={22} label="Add" onPress={addMenu} />
          </View>
        )}
      </View>

      {busy && (
        <View style={styles.busy}>
          <ActivityIndicator color={colors.accent} />
          <Text style={styles.busyText}>{busy}</Text>
        </View>
      )}

      {loading ? (
        <SkeletonRows count={7} />
      ) : error && !items.length ? (
        <EmptyState
          icon="cloud-offline-outline"
          tone="error"
          title="Couldn't load this folder"
          text={errorMessage(error)}
          action={{ label: 'Try again', onPress: refresh }}
        />
      ) : (
        <FlatList
          data={items}
          keyExtractor={(i) => i.key}
          contentContainerStyle={{ padding: space(4), gap: space(2), paddingBottom: insets.bottom + 140 }}
          refreshControl={
            <RefreshControl
              refreshing={folders.isRefetching || (files.isRefetching && !files.isFetchingNextPage)}
              onRefresh={refresh}
              tintColor={colors.accent}
            />
          }
          onEndReached={() => files.hasNextPage && !files.isFetchingNextPage && void files.fetchNextPage()}
          onEndReachedThreshold={0.5}
          ListHeaderComponent={
            uploads.length ? (
              <View style={styles.uploads}>
                {uploads.slice(0, 4).map((t) => (
                  <Pressable key={t.id} style={styles.uploadRow} onPress={() => router.push('/transfers')}>
                    <Ionicons
                      name={t.status === 'failed' ? 'alert-circle' : 'arrow-up-circle'}
                      size={20}
                      color={t.status === 'failed' ? colors.danger : colors.accent}
                    />
                    <View style={{ flex: 1, gap: 4 }}>
                      <Text style={styles.uploadName} numberOfLines={1}>
                        {t.name}
                      </Text>
                      <ProgressBar value={t.size ? t.bytes_done / t.size : 0} color={t.status === 'failed' ? colors.danger : undefined} height={4} />
                    </View>
                    <Text style={styles.uploadMeta}>
                      {t.status === 'failed' ? 'Failed' : t.status === 'queued' ? 'Waiting' : t.status === 'paused' ? 'Paused' : `${Math.round((t.bytes_done / Math.max(1, t.size)) * 100)}%`}
                    </Text>
                  </Pressable>
                ))}
                {uploads.length > 4 && <Text style={styles.uploadMore}>+{uploads.length - 4} more in Transfers</Text>}
              </View>
            ) : undefined
          }
          ListEmptyComponent={
            uploads.length ? undefined : (
              <EmptyState
                icon={here.id ? 'folder-open-outline' : 'documents-outline'}
                title={here.id ? 'This folder is empty' : 'No files yet'}
                text="Upload from Photos or the Files app, or create a folder."
                action={{ label: 'Add files', onPress: addMenu }}
              />
            )
          }
          ListFooterComponent={files.isFetchingNextPage ? <ActivityIndicator color={colors.accent} style={{ margin: 16 }} /> : undefined}
          renderItem={({ item }) => (
            <Row
              item={item}
              selecting={selecting}
              selected={selected.has(item.key)}
              onPress={() => {
                if (selecting) toggle(item.key);
                else if (item.type === 'folder') go([...crumbs, { id: item.folder.id, name: item.folder.name }]);
                else openFile(item.asset);
              }}
              onLongPress={() => (selecting ? toggle(item.key) : startSelect(item.key))}
              onMore={() => itemMenu(item)}
            />
          )}
        />
      )}

      {selecting && (
        <SelectionBar
          actions={[
            {
              icon: 'folder-outline',
              label: 'Move',
              disabled: !selected.size,
              onPress: () => setPicker({ itemKeys: [...selected] }),
            },
            {
              icon: 'download-outline',
              label: 'Download',
              disabled: !chosenAssets.length || chosenFolders.length > 0,
              onPress: () => void download(chosenAssets),
            },
            {
              icon: 'share-outline',
              label: 'Share',
              disabled: chosenAssets.length !== 1 || chosenFolders.length > 0,
              onPress: () => void withBusy('Preparing…', () => shareAsset(chosenAssets[0])),
            },
            ...(chosen.length === 1
              ? [{ icon: 'pencil-outline' as const, label: 'Rename', onPress: () => rename(chosen[0]) }]
              : []),
            {
              icon: 'trash-outline',
              label: 'Delete',
              destructive: true,
              disabled: !selected.size,
              onPress: () => void deleteItems(chosen),
            },
          ]}
        />
      )}

      <FolderPicker
        visible={!!picker}
        onClose={() => setPicker(null)}
        excludeIds={excludeIds}
        title={picker && picker.itemKeys.length > 1 ? `Move ${picker.itemKeys.length} items` : 'Move to…'}
        startPath={crumbs}
        onPick={(id, name) => picker && void moveItems(picker.itemKeys, id, name)}
      />
    </View>
  );
}

function Row(props: {
  item: Item;
  selecting: boolean;
  selected: boolean;
  onPress: () => void;
  onLongPress: () => void;
  onMore: () => void;
}) {
  const { item, selecting, selected } = props;
  const isFolder = item.type === 'folder';
  return (
    <Pressable
      style={({ pressed }) => [styles.row, selected && styles.rowSelected, pressed && { opacity: 0.85 }]}
      onPress={props.onPress}
      onLongPress={props.onLongPress}
      delayLongPress={300}
    >
      {selecting && (
        <View style={[styles.check, selected && styles.checkOn]}>
          {selected && <Ionicons name="checkmark" size={14} color="#fff" />}
        </View>
      )}
      {isFolder ? (
        <View style={styles.iconBox}>
          <Ionicons name="folder" size={26} color={colors.accent} />
        </View>
      ) : item.asset.kind !== 'file' && item.asset.status === 'ready' ? (
        <AssetImage asset={item.asset} style={styles.thumb} contentFit="cover" cachePolicy="disk" recyclingKey={item.asset.id} />
      ) : (
        <View style={styles.iconBox}>
          <Ionicons name={iconFor(item.asset)} size={24} color={colors.textDim} />
        </View>
      )}
      <View style={{ flex: 1 }}>
        <Text style={styles.rowName} numberOfLines={1}>
          {isFolder ? item.folder.name : item.asset.original_name}
        </Text>
        <Text style={styles.rowMeta}>
          {isFolder
            ? 'Folder'
            : `${formatBytes(item.asset.size_bytes)} · ${new Date(item.asset.created_at).toLocaleDateString()}`}
        </Text>
      </View>
      {!selecting && (
        <Pressable onPress={props.onMore} hitSlop={12} style={styles.more} accessibilityLabel="More actions">
          <Ionicons name="ellipsis-horizontal" size={18} color={colors.textDim} />
        </Pressable>
      )}
      {!selecting && isFolder && <Ionicons name="chevron-forward" size={16} color={colors.textDim} />}
    </Pressable>
  );
}

const styles = StyleSheet.create({
  screen: { flex: 1, backgroundColor: colors.bg },
  header: { paddingHorizontal: space(4), paddingBottom: space(2) },
  titleRow: { flexDirection: 'row', alignItems: 'flex-end', gap: space(2) },
  selectHeader: { flexDirection: 'row', alignItems: 'center', justifyContent: 'space-between', height: 52 },
  selectCount: { color: colors.text, fontSize: 17, fontWeight: '700' },
  link: { color: colors.accent, fontSize: 16 },
  crumbs: { alignItems: 'center', paddingBottom: 2 },
  crumbWrap: { flexDirection: 'row', alignItems: 'center', gap: 2, marginRight: 4 },
  crumb: { color: colors.accent, fontSize: 15, maxWidth: 140 },
  title: { color: colors.text, fontSize: 34, fontWeight: '800' },
  busy: { flexDirection: 'row', gap: space(2), alignItems: 'center', paddingHorizontal: space(4), paddingBottom: space(1) },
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
  rowSelected: { borderColor: colors.accent, backgroundColor: colors.accentSoft },
  iconBox: { width: 44, height: 44, borderRadius: radius.sm, backgroundColor: colors.surfaceHigh, alignItems: 'center', justifyContent: 'center' },
  thumb: { width: 44, height: 44, borderRadius: radius.sm, backgroundColor: colors.surfaceHigh },
  rowName: { color: colors.text, fontSize: 16, fontWeight: '600' },
  rowMeta: { color: colors.textDim, fontSize: 13, marginTop: 2 },
  more: { padding: space(1) },
  check: {
    width: 22,
    height: 22,
    borderRadius: 11,
    borderWidth: 1.5,
    borderColor: colors.textDim,
    alignItems: 'center',
    justifyContent: 'center',
  },
  checkOn: { backgroundColor: colors.accent, borderColor: colors.accent },
  uploads: { gap: space(2), marginBottom: space(2) },
  uploadRow: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: space(3),
    backgroundColor: colors.surface,
    borderRadius: radius.md,
    padding: space(3),
    borderWidth: 1,
    borderColor: colors.border,
    borderStyle: 'dashed',
  },
  uploadName: { color: colors.text, fontSize: 14, fontWeight: '600' },
  uploadMeta: { color: colors.textDim, fontSize: 12, minWidth: 44, textAlign: 'right' },
  uploadMore: { color: colors.textDim, fontSize: 13, textAlign: 'center' },
});
