import Ionicons from '@expo/vector-icons/Ionicons';
import { useQueryClient, type InfiniteData } from '@tanstack/react-query';
import * as FileSystem from 'expo-file-system/legacy';
import * as Haptics from 'expo-haptics';
import { Image } from 'expo-image';
import * as MediaLibrary from 'expo-media-library/legacy';
import { router, useLocalSearchParams } from 'expo-router';
import * as Sharing from 'expo-sharing';
import { useVideoPlayer, VideoView } from 'expo-video';
import { useEffect, useMemo, useRef, useState } from 'react';
import { ActivityIndicator, Alert, FlatList, Pressable, ScrollView, StyleSheet, Text, useWindowDimensions, View } from 'react-native';
import { useSafeAreaInsets } from 'react-native-safe-area-context';

import { api } from '../../lib/api';
import { formatBytes } from '../../lib/format';
import { colors, space } from '../../lib/theme';
import type { Asset, AssetPage } from '../../lib/types';

/** Download the original to the cache folder and return its local URI. */
async function downloadOriginal(a: Asset): Promise<string> {
  const src = api.original(a);
  const dest = `${FileSystem.cacheDirectory}${a.id}-${a.original_name.replace(/[^\w.-]/g, '_')}`;
  const res = await FileSystem.downloadAsync(src.uri, dest, { headers: src.headers });
  if (res.status !== 200) throw new Error(`Download failed (${res.status})`);
  return res.uri;
}

function PhotoPage({ asset, width, height }: { asset: Asset; width: number; height: number }) {
  return (
    // iOS ScrollView gives native pinch-to-zoom and double-tap behaviour for free.
    <ScrollView
      style={{ width, height }}
      contentContainerStyle={{ width, height }}
      maximumZoomScale={4}
      minimumZoomScale={1}
      centerContent
      showsHorizontalScrollIndicator={false}
      showsVerticalScrollIndicator={false}
    >
      <Image
        source={api.thumb(asset, 'preview')}
        placeholder={api.thumb(asset, 'thumb')}
        style={{ width, height }}
        contentFit="contain"
        cachePolicy="disk"
        transition={120}
      />
    </ScrollView>
  );
}

function VideoPage({ asset, width, height, active }: { asset: Asset; width: number; height: number; active: boolean }) {
  const player = useVideoPlayer(api.original(asset), (p) => {
    p.loop = false;
  });
  useEffect(() => {
    if (!active) player.pause();
  }, [active, player]);
  return <VideoView player={player} style={{ width, height }} contentFit="contain" nativeControls />;
}

export default function Viewer() {
  const { id } = useLocalSearchParams<{ id: string }>();
  const { width, height } = useWindowDimensions();
  const insets = useSafeAreaInsets();
  const qc = useQueryClient();
  const [busy, setBusy] = useState(false);

  const assets = useMemo(() => {
    const data = qc.getQueryData<InfiniteData<AssetPage>>(['timeline']);
    return data?.pages.flatMap((p) => p.items) ?? [];
  }, [qc]);
  const startIndex = Math.max(0, assets.findIndex((a) => a.id === id));
  const [index, setIndex] = useState(startIndex);
  const current = assets[index];
  const listRef = useRef<FlatList<Asset>>(null);

  async function save() {
    if (!current) return;
    setBusy(true);
    try {
      const perm = await MediaLibrary.requestPermissionsAsync(true);
      if (!perm.granted) throw new Error('Allow PiVault to add to Photos in Settings');
      await MediaLibrary.saveToLibraryAsync(await downloadOriginal(current));
      Haptics.notificationAsync(Haptics.NotificationFeedbackType.Success);
    } catch (e) {
      Alert.alert('Could not save', e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }

  async function share() {
    if (!current) return;
    setBusy(true);
    try {
      await Sharing.shareAsync(await downloadOriginal(current), { mimeType: current.mime });
    } catch (e) {
      Alert.alert('Could not share', e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }

  function remove() {
    if (!current) return;
    Alert.alert('Move to trash?', 'It stays on the server for 30 days.', [
      { text: 'Cancel', style: 'cancel' },
      {
        text: 'Delete',
        style: 'destructive',
        onPress: async () => {
          await api.deleteAsset(current.id);
          Haptics.notificationAsync(Haptics.NotificationFeedbackType.Warning);
          await qc.invalidateQueries({ queryKey: ['timeline'] });
          router.back();
        },
      },
    ]);
  }

  if (!current) {
    return (
      <View style={styles.screen}>
        <Text style={{ color: colors.textDim, margin: 40 }}>Not found.</Text>
      </View>
    );
  }

  return (
    <View style={styles.screen}>
      <FlatList
        ref={listRef}
        data={assets}
        horizontal
        pagingEnabled
        initialScrollIndex={startIndex}
        getItemLayout={(_, i) => ({ length: width, offset: width * i, index: i })}
        keyExtractor={(a) => a.id}
        showsHorizontalScrollIndicator={false}
        windowSize={3}
        onMomentumScrollEnd={(e) => setIndex(Math.round(e.nativeEvent.contentOffset.x / width))}
        renderItem={({ item, index: i }) =>
          item.kind === 'video' ? (
            <VideoPage asset={item} width={width} height={height} active={i === index} />
          ) : (
            <PhotoPage asset={item} width={width} height={height} />
          )
        }
      />

      <View style={[styles.topBar, { paddingTop: insets.top + space(1) }]}>
        <Pressable onPress={() => router.back()} hitSlop={12} style={styles.round}>
          <Ionicons name="chevron-down" size={22} color="#fff" />
        </Pressable>
        <View style={{ alignItems: 'center' }}>
          <Text style={styles.date}>
            {new Date(current.sort_at).toLocaleDateString(undefined, { dateStyle: 'medium' })}
          </Text>
          <Text style={styles.meta}>
            {current.width && current.height ? `${current.width}×${current.height} · ` : ''}
            {formatBytes(current.size_bytes)}
          </Text>
        </View>
        <View style={{ width: 38 }}>{busy && <ActivityIndicator color="#fff" />}</View>
      </View>

      <View style={[styles.bottomBar, { paddingBottom: insets.bottom + space(2) }]}>
        <Pressable onPress={share} style={styles.action}>
          <Ionicons name="share-outline" size={24} color="#fff" />
        </Pressable>
        <Pressable onPress={save} style={styles.action}>
          <Ionicons name="download-outline" size={24} color="#fff" />
        </Pressable>
        <Pressable onPress={remove} style={styles.action}>
          <Ionicons name="trash-outline" size={24} color={colors.danger} />
        </Pressable>
      </View>
    </View>
  );
}

const styles = StyleSheet.create({
  screen: { flex: 1, backgroundColor: '#000' },
  topBar: {
    position: 'absolute',
    left: 0,
    right: 0,
    top: 0,
    flexDirection: 'row',
    justifyContent: 'space-between',
    alignItems: 'center',
    paddingHorizontal: space(4),
  },
  round: {
    width: 38,
    height: 38,
    borderRadius: 19,
    backgroundColor: 'rgba(0,0,0,0.45)',
    alignItems: 'center',
    justifyContent: 'center',
  },
  date: { color: '#fff', fontSize: 15, fontWeight: '700' },
  meta: { color: 'rgba(255,255,255,0.7)', fontSize: 12, marginTop: 2 },
  bottomBar: {
    position: 'absolute',
    left: 0,
    right: 0,
    bottom: 0,
    flexDirection: 'row',
    justifyContent: 'space-around',
    paddingTop: space(3),
    backgroundColor: 'rgba(0,0,0,0.35)',
  },
  action: { padding: space(2) },
});
