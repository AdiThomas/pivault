import Ionicons from '@expo/vector-icons/Ionicons';
import { Image } from 'expo-image';
import { memo } from 'react';
import { Pressable, StyleSheet, Text, View } from 'react-native';

import { api } from '../lib/api';
import { formatDuration } from '../lib/format';
import { colors } from '../lib/theme';
import type { Asset } from '../lib/types';

interface Props {
  asset: Asset;
  size: number;
  onPress: (a: Asset) => void;
  onLongPress?: (a: Asset) => void;
  selecting?: boolean;
  selected?: boolean;
}

function ThumbInner({ asset, size, onPress, onLongPress, selecting, selected }: Props) {
  const ready = asset.status === 'ready';
  const isFile = asset.kind === 'file';
  return (
    <Pressable
      onPress={() => onPress(asset)}
      onLongPress={onLongPress ? () => onLongPress(asset) : undefined}
      delayLongPress={300}
      style={{ width: size, height: size, padding: 1 }}
      accessibilityLabel={asset.original_name}
      accessibilityState={{ selected: !!selected }}
    >
      <View style={styles.cell}>
        {ready && !isFile ? (
          <>
          <Ionicons name={asset.kind === 'video' ? 'film-outline' : 'image-outline'} size={20} color={colors.border} />
          <Image
            source={api.thumb(asset)}
            style={StyleSheet.absoluteFill}
            contentFit="cover"
            cachePolicy="disk"
            recyclingKey={asset.id}
            transition={150}
          />
          </>
        ) : isFile ? (
          <View style={{ alignItems: 'center', padding: 6 }}>
            <Ionicons name="document-outline" size={26} color={colors.textDim} />
            <Text style={styles.fileName} numberOfLines={2}>
              {asset.original_name}
            </Text>
          </View>
        ) : (
          <Ionicons name={asset.status === 'failed' ? 'alert-circle' : 'hourglass'} size={20} color={colors.textDim} />
        )}
        {asset.kind === 'video' && (
          <View style={styles.badge}>
            <Ionicons name="play" size={10} color="#fff" />
            <Text style={styles.badgeText}>{formatDuration(asset.duration_s)}</Text>
          </View>
        )}
        {selecting && (
          <>
            {selected && <View style={styles.selectedTint} />}
            <View style={[styles.check, selected && styles.checkOn]}>
              {selected && <Ionicons name="checkmark" size={14} color="#fff" />}
            </View>
          </>
        )}
      </View>
    </Pressable>
  );
}

export const Thumb = memo(ThumbInner);

const styles = StyleSheet.create({
  cell: {
    flex: 1,
    backgroundColor: colors.surface,
    alignItems: 'center',
    justifyContent: 'center',
    overflow: 'hidden',
  },
  fileName: { color: colors.textDim, fontSize: 10, textAlign: 'center', marginTop: 4 },
  badge: {
    position: 'absolute',
    right: 4,
    bottom: 4,
    flexDirection: 'row',
    alignItems: 'center',
    gap: 2,
    backgroundColor: 'rgba(0,0,0,0.55)',
    borderRadius: 6,
    paddingHorizontal: 4,
    paddingVertical: 1,
  },
  badgeText: { color: '#fff', fontSize: 10, fontWeight: '600' },
  selectedTint: { position: 'absolute', top: 0, left: 0, right: 0, bottom: 0, backgroundColor: 'rgba(124, 92, 255, 0.28)' },
  check: {
    position: 'absolute',
    top: 6,
    right: 6,
    width: 22,
    height: 22,
    borderRadius: 11,
    borderWidth: 1.5,
    borderColor: '#fff',
    backgroundColor: 'rgba(0,0,0,0.25)',
    alignItems: 'center',
    justifyContent: 'center',
  },
  checkOn: { backgroundColor: colors.accent, borderColor: colors.accent },
});
