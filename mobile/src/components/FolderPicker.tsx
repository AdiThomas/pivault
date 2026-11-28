import Ionicons from '@expo/vector-icons/Ionicons';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import * as Haptics from 'expo-haptics';
import { useEffect, useState } from 'react';
import { Alert, FlatList, Pressable, ScrollView, StyleSheet, Text, View } from 'react-native';

import { api, errorMessage } from '../lib/api';
import { colors, radius, space } from '../lib/theme';
import { Sheet } from './Sheet';
import { EmptyState, PrimaryButton, SkeletonRows } from './ui';

type Crumb = { id: string | null; name: string };

/** Sheet for choosing a destination folder: browse down, tap a crumb to go back up, "Move here". */
export function FolderPicker(props: {
  visible: boolean;
  onClose: () => void;
  onPick: (folderId: string | null, name: string) => void;
  title?: string;
  actionLabel?: string;
  /** Folders that cannot be a destination (a folder being moved, and so its subtree). */
  excludeIds?: string[];
  startPath?: Crumb[];
}) {
  const qc = useQueryClient();
  const [path, setPath] = useState<Crumb[]>(props.startPath ?? [{ id: null, name: 'Files' }]);
  const here = path[path.length - 1];
  useEffect(() => {
    if (props.visible) setPath(props.startPath ?? [{ id: null, name: 'Files' }]);
  }, [props.visible]);

  const folders = useQuery({
    queryKey: ['folders', here.id],
    queryFn: () => api.folders(here.id),
    enabled: props.visible,
  });
  const exclude = new Set(props.excludeIds ?? []);
  const blocked = here.id !== null && exclude.has(here.id);

  function newFolder() {
    Alert.prompt('New folder', `Inside “${here.name}”`, async (name) => {
      if (!name?.trim()) return;
      try {
        const f = await api.createFolder(name.trim(), here.id);
        await qc.invalidateQueries({ queryKey: ['folders', here.id] });
        Haptics.selectionAsync();
        setPath((p) => [...p, { id: f.id, name: f.name }]);
      } catch (e) {
        Alert.alert('Could not create folder', errorMessage(e));
      }
    });
  }

  return (
    <Sheet visible={props.visible} onClose={props.onClose} title={props.title ?? 'Move to…'} tall>
      <ScrollView horizontal showsHorizontalScrollIndicator={false} contentContainerStyle={styles.crumbs}>
        {path.map((c, i) => (
          <View key={`${c.id ?? 'root'}-${i}`} style={styles.crumbWrap}>
            {i > 0 && <Ionicons name="chevron-forward" size={14} color={colors.textDim} />}
            <Pressable onPress={() => setPath((p) => p.slice(0, i + 1))} hitSlop={6}>
              <Text style={[styles.crumb, i === path.length - 1 && styles.crumbHere]} numberOfLines={1}>
                {c.name}
              </Text>
            </Pressable>
          </View>
        ))}
      </ScrollView>

      <View style={{ flex: 1 }}>
        {folders.isLoading ? (
          <SkeletonRows count={5} height={52} />
        ) : folders.isError ? (
          <EmptyState icon="cloud-offline-outline" tone="error" title="Couldn't load folders" text={errorMessage(folders.error)} action={{ label: 'Retry', onPress: () => void folders.refetch() }} />
        ) : (
          <FlatList
            data={folders.data ?? []}
            keyExtractor={(f) => f.id}
            contentContainerStyle={{ paddingHorizontal: space(4), gap: space(2), paddingBottom: space(4) }}
            ListEmptyComponent={<Text style={styles.empty}>No subfolders here.</Text>}
            renderItem={({ item }) => {
              const disabled = exclude.has(item.id);
              return (
                <Pressable
                  disabled={disabled}
                  onPress={() => {
                    Haptics.selectionAsync();
                    setPath((p) => [...p, { id: item.id, name: item.name }]);
                  }}
                  style={({ pressed }) => [styles.row, (pressed || disabled) && { opacity: disabled ? 0.35 : 0.7 }]}
                >
                  <Ionicons name="folder" size={22} color={colors.accent} />
                  <Text style={styles.rowName} numberOfLines={1}>
                    {item.name}
                  </Text>
                  <Ionicons name="chevron-forward" size={16} color={colors.textDim} />
                </Pressable>
              );
            }}
          />
        )}
      </View>

      <View style={styles.footer}>
        <Pressable onPress={newFolder} style={styles.newFolder} hitSlop={6}>
          <Ionicons name="add-circle-outline" size={20} color={colors.accent} />
          <Text style={styles.newFolderText}>New folder</Text>
        </Pressable>
        <View style={{ flex: 1 }}>
          <PrimaryButton
            label={props.actionLabel ?? `Move to ${here.name}`}
            disabled={blocked}
            onPress={() => {
              Haptics.impactAsync(Haptics.ImpactFeedbackStyle.Medium);
              props.onPick(here.id, here.name);
            }}
          />
        </View>
      </View>
    </Sheet>
  );
}

const styles = StyleSheet.create({
  crumbs: { paddingHorizontal: space(4), paddingBottom: space(3), alignItems: 'center' },
  crumbWrap: { flexDirection: 'row', alignItems: 'center', gap: space(1), marginRight: space(1) },
  crumb: { color: colors.accent, fontSize: 15, maxWidth: 160 },
  crumbHere: { color: colors.text, fontWeight: '700' },
  row: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: space(3),
    backgroundColor: colors.surfaceHigh,
    borderRadius: radius.md,
    padding: space(3.5),
  },
  rowName: { color: colors.text, fontSize: 16, fontWeight: '600', flex: 1 },
  empty: { color: colors.textDim, textAlign: 'center', marginTop: space(8) },
  footer: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: space(3),
    paddingHorizontal: space(4),
    paddingTop: space(3),
    borderTopWidth: StyleSheet.hairlineWidth,
    borderTopColor: colors.border,
  },
  newFolder: { flexDirection: 'row', alignItems: 'center', gap: space(1) },
  newFolderText: { color: colors.accent, fontSize: 15, fontWeight: '600' },
});
