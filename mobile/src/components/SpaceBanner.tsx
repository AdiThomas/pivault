import Ionicons from '@expo/vector-icons/Ionicons';
import { useQuery } from '@tanstack/react-query';
import { StyleSheet, Text, View, type ViewStyle } from 'react-native';

import { api } from '../lib/api';
import { formatBytes } from '../lib/format';
import { useSpace } from '../lib/space';
import { colors, radius, space } from '../lib/theme';

/**
 * Warns when the Pi refused an upload with 507 (out of space) or /api/stats says it is low
 * on space. Renders nothing otherwise.
 */
export function SpaceBanner({ style }: { style?: ViewStyle }) {
  const outOfSpaceAt = useSpace((s) => s.outOfSpaceAt);
  const stats = useQuery({ queryKey: ['stats'], queryFn: api.stats, staleTime: 60_000 });
  const low = stats.data?.low_space === true;
  if (outOfSpaceAt === null && !low) return null;
  const min = stats.data?.min_free_bytes;
  return (
    <View style={[styles.banner, outOfSpaceAt !== null && styles.full, style]} accessibilityRole="alert">
      <Ionicons name="warning" size={18} color={outOfSpaceAt !== null ? colors.danger : colors.warn} />
      <View style={{ flex: 1 }}>
        <Text style={styles.title}>{outOfSpaceAt !== null ? 'Pi is out of space' : 'Pi is almost out of space'}</Text>
        <Text style={styles.text}>
          {outOfSpaceAt !== null
            ? 'Your Pi refused the last upload. Uploads and backup are stopped; free up space on the Pi, then tap Retry.'
            : `Less than ${min ? formatBytes(min) : 'the minimum'} free. New uploads will be refused until you free up space.`}
        </Text>
      </View>
    </View>
  );
}

const styles = StyleSheet.create({
  banner: {
    flexDirection: 'row',
    gap: space(3),
    padding: space(4),
    borderRadius: radius.md,
    backgroundColor: 'rgba(255, 181, 71, 0.12)',
    borderWidth: 1,
    borderColor: colors.warn,
  },
  full: { backgroundColor: colors.dangerSoft, borderColor: colors.danger },
  title: { color: colors.text, fontSize: 15, fontWeight: '700' },
  text: { color: colors.textDim, fontSize: 13, marginTop: 2 },
});
