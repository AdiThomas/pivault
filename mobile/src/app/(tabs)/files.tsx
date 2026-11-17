import Ionicons from '@expo/vector-icons/Ionicons';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import * as DocumentPicker from 'expo-document-picker';
import * as FileSystem from 'expo-file-system/legacy';
import * as Haptics from 'expo-haptics';
import * as Sharing from 'expo-sharing';
import { useState } from 'react';
import { ActivityIndicator, Alert, FlatList, Pressable, RefreshControl, StyleSheet, Text, View } from 'react-native';
import { useSafeAreaInsets } from 'react-native-safe-area-context';

import { api, refreshTokens } from '../../lib/api';
import { getSession } from '../../lib/auth';
import { formatBytes } from '../../lib/format';
import { colors, radius, space } from '../../lib/theme';
import type { Asset, Folder } from '../../lib/types';

type Crumb = { id: string | null; name: string };
type Item = { type: 'folder'; folder: Folder } | { type: 'file'; asset: Asset };

async function uploadFile(uri: string, name: string, mime: string, folderId: string | null, retry = true) {
  const s = await getSession();
  if (!s) throw new Error('Not logged in');
  const res = await FileSystem.uploadAsync(`${s.serverUrl}/api/assets`, uri, {
    httpMethod: 'POST',
    uploadType: FileSystem.FileSystemUploadType.MULTIPART,
    fieldName: 'file',
    mimeType: mime,
    parameters: folderId ? { folder_id: folderId } : {},
    headers: { Authorization: `Bearer ${s.accessToken}` },
  });
  if (res.status === 401 && retry && (await refreshTokens())) return uploadFile(uri, name, mime, folderId, false);
  if (res.status !== 201) throw new Error(`${name}: upload failed (${res.status})`);
}

function iconFor(a: Asset): keyof typeof Ionicons.glyphMap {
  if (a.kind === 'photo') return 'image-outline';
  if (a.kind === 'video') return 'film-outline';
  if (a.mime === 'application/pdf') return 'document-text-outline';
  return 'document-outline';
}

export default function Files() {
  const insets = useSafeAreaInsets();
  const qc = useQueryClient();
  const [path, setPath] = useState<Crumb[]>([{ id: null, name: 'Files' }]);
  const [busy, setBusy] = useState<string | null>(null);
  const here = path[path.length - 1];

  const folders = useQuery({ queryKey: ['folders', here.id], queryFn: () => api.folders(here.id) });
  const files = useQuery({ queryKey: ['folder-assets', here.id], queryFn: () => api.folderAssets(here.id) });

  const items: Item[] = [
    ...(folders.data ?? []).map((f) => ({ type: 'folder' as const, folder: f })),
    ...(files.data?.items ?? []).map((a) => ({ type: 'file' as const, asset: a })),
  ];

  function refresh() {
    qc.invalidateQueries({ queryKey: ['folders', here.id] });
    qc.invalidateQueries({ queryKey: ['folder-assets', here.id] });
  }

  async function pickAndUpload() {
    const result = await DocumentPicker.getDocumentAsync({ multiple: true, copyToCacheDirectory: true });
    if (result.canceled) return;
    try {
      for (const [i, f] of result.assets.entries()) {
        setBusy(`Uploading ${i + 1} of ${result.assets.length}`);
        await uploadFile(f.uri, f.name, f.mimeType ?? 'application/octet-stream', here.id);
      }
      Haptics.notificationAsync(Haptics.NotificationFeedbackType.Success);
    } catch (e) {
      Alert.alert('Upload failed', e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(null);
      refresh();
    }
  }

  function newFolder() {
    Alert.prompt('New folder', undefined, async (name) => {
      if (!name?.trim()) return;
      try {
        await api.createFolder(name.trim(), here.id);
        refresh();
      } catch (e) {
        Alert.alert('Could not create folder', e instanceof Error ? e.message : String(e));
      }
    });
  }

  async function openFile(a: Asset) {
    setBusy(`Downloading ${a.original_name}`);
    try {
      const src = api.original(a);
      const dest = `${FileSystem.cacheDirectory}${a.id}-${a.original_name.replace(/[^\w.-]/g, '_')}`;
      const res = await FileSystem.downloadAsync(src.uri, dest, { headers: src.headers });
      if (res.status !== 200) throw new Error(`Download failed (${res.status})`);
      // The share sheet previews the file and offers "Save to Files", AirDrop, etc.
      await Sharing.shareAsync(res.uri, { mimeType: a.mime });
    } catch (e) {
      Alert.alert('Could not open', e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(null);
    }
  }

  return (
    <View style={styles.screen}>
      <View style={[styles.header, { paddingTop: insets.top + space(2) }]}>
        <View style={{ flex: 1 }}>
          {path.length > 1 && (
            <Pressable onPress={() => setPath((p) => p.slice(0, -1))} hitSlop={10} style={styles.back}>
              <Ionicons name="chevron-back" size={18} color={colors.accent} />
              <Text style={styles.backText}>{path[path.length - 2].name}</Text>
            </Pressable>
          )}
          <Text style={styles.title} numberOfLines={1}>
            {here.name}
          </Text>
        </View>
        <Pressable onPress={newFolder} style={styles.iconButton} hitSlop={8}>
          <Ionicons name="folder-open-outline" size={20} color={colors.text} />
        </Pressable>
        <Pressable onPress={pickAndUpload} style={[styles.iconButton, { backgroundColor: colors.accent }]} hitSlop={8}>
          <Ionicons name="add" size={22} color="#fff" />
        </Pressable>
      </View>

      {busy && (
        <View style={styles.busy}>
          <ActivityIndicator color={colors.accent} />
          <Text style={styles.busyText}>{busy}</Text>
        </View>
      )}

      <FlatList
        data={items}
        keyExtractor={(i) => (i.type === 'folder' ? `f-${i.folder.id}` : i.asset.id)}
        contentContainerStyle={{ padding: space(4), gap: space(2), paddingBottom: insets.bottom + 100 }}
        refreshControl={
          <RefreshControl refreshing={folders.isRefetching || files.isRefetching} onRefresh={refresh} tintColor={colors.accent} />
        }
        ListEmptyComponent={
          folders.isLoading || files.isLoading ? (
            <ActivityIndicator color={colors.accent} style={{ marginTop: 40 }} />
          ) : (
            <Text style={styles.empty}>Empty. Tap + to upload from the Files app.</Text>
          )
        }
        renderItem={({ item }) =>
          item.type === 'folder' ? (
            <Pressable
              style={styles.row}
              onPress={() => setPath((p) => [...p, { id: item.folder.id, name: item.folder.name }])}
            >
              <Ionicons name="folder" size={26} color={colors.accent} />
              <Text style={styles.rowName}>{item.folder.name}</Text>
              <Ionicons name="chevron-forward" size={18} color={colors.textDim} />
            </Pressable>
          ) : (
            <Pressable style={styles.row} onPress={() => openFile(item.asset)}>
              <Ionicons name={iconFor(item.asset)} size={26} color={colors.textDim} />
              <View style={{ flex: 1 }}>
                <Text style={styles.rowName} numberOfLines={1}>
                  {item.asset.original_name}
                </Text>
                <Text style={styles.rowMeta}>
                  {formatBytes(item.asset.size_bytes)} · {new Date(item.asset.created_at).toLocaleDateString()}
                </Text>
              </View>
            </Pressable>
          )
        }
      />
    </View>
  );
}

const styles = StyleSheet.create({
  screen: { flex: 1, backgroundColor: colors.bg },
  header: {
    flexDirection: 'row',
    alignItems: 'flex-end',
    gap: space(2),
    paddingHorizontal: space(4),
    paddingBottom: space(2),
  },
  back: { flexDirection: 'row', alignItems: 'center', marginBottom: 2 },
  backText: { color: colors.accent, fontSize: 15 },
  title: { color: colors.text, fontSize: 34, fontWeight: '800' },
  iconButton: {
    width: 38,
    height: 38,
    borderRadius: 19,
    backgroundColor: colors.surfaceHigh,
    alignItems: 'center',
    justifyContent: 'center',
  },
  busy: { flexDirection: 'row', gap: space(2), alignItems: 'center', paddingHorizontal: space(4) },
  busyText: { color: colors.textDim },
  row: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: space(3),
    backgroundColor: colors.surface,
    borderRadius: radius.md,
    padding: space(3.5),
  },
  rowName: { color: colors.text, fontSize: 16, fontWeight: '600', flexShrink: 1, flexGrow: 1 },
  rowMeta: { color: colors.textDim, fontSize: 13, marginTop: 2 },
  empty: { color: colors.textDim, textAlign: 'center', marginTop: 60 },
});
