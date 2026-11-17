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
}

function ThumbInner({ asset, size, onPress }: Props) {
  const ready = asset.status === 'ready';
  return (
    <Pressable onPress={() => onPress(asset)} style={{ width: size, height: size, padding: 1 }}>
      <View style={styles.cell}>
        {ready ? (
          <Image
            source={api.thumb(asset)}
            style={StyleSheet.absoluteFill}
            contentFit="cover"
            cachePolicy="disk"
            recyclingKey={asset.id}
            transition={150}
          />
        ) : (
          <Ionicons name={asset.status === 'failed' ? 'alert-circle' : 'hourglass'} size={20} color={colors.textDim} />
        )}
        {asset.kind === 'video' && (
          <View style={styles.badge}>
            <Ionicons name="play" size={10} color="#fff" />
            <Text style={styles.badgeText}>{formatDuration(asset.duration_s)}</Text>
          </View>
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
});
