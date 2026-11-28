import Ionicons from '@expo/vector-icons/Ionicons';
import { BlurView } from 'expo-blur';
import { router } from 'expo-router';
import { Pressable, StyleSheet, Text, View } from 'react-native';

import { useChrome } from '../lib/chrome';
import { colors, space } from '../lib/theme';
import { useTransferSummary } from '../lib/transfers';

/** Small floating pill shown while transfers are running; tap to open the Transfers screen. */
export function TransferPill({ bottom }: { bottom: number }) {
  const s = useTransferSummary();
  const hidden = useChrome((c) => c.selectionBar);
  if (hidden || (s.active === 0 && s.failed === 0)) return null;
  const failedOnly = s.active === 0;
  const label = failedOnly
    ? `${s.failed} transfer${s.failed === 1 ? '' : 's'} failed`
    : s.uploads && s.downloads
      ? `${s.active} transfers · ${Math.round(s.ratio * 100)}%`
      : `${s.uploads ? 'Uploading' : 'Downloading'} ${s.active} · ${Math.round(s.ratio * 100)}%`;
  return (
    <View style={[styles.wrap, { bottom }]} pointerEvents="box-none">
      <Pressable onPress={() => router.push('/transfers')} style={({ pressed }) => pressed && { opacity: 0.8 }}>
        <BlurView tint="dark" intensity={90} style={styles.pill}>
          <Ionicons
            name={failedOnly ? 'alert-circle' : s.uploads ? 'arrow-up-circle' : 'arrow-down-circle'}
            size={18}
            color={failedOnly ? colors.danger : colors.accent}
          />
          <Text style={styles.text}>{label}</Text>
          {!failedOnly && (
            <View style={styles.track}>
              <View style={[styles.fill, { width: `${Math.max(4, s.ratio * 100)}%` }]} />
            </View>
          )}
        </BlurView>
      </Pressable>
    </View>
  );
}

const styles = StyleSheet.create({
  wrap: { position: 'absolute', left: 0, right: 0, alignItems: 'center', zIndex: 10 },
  pill: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: space(2),
    paddingHorizontal: space(3.5),
    paddingVertical: space(2),
    borderRadius: 999,
    overflow: 'hidden',
    borderWidth: 1,
    borderColor: colors.border,
    backgroundColor: 'rgba(22,22,29,0.75)',
  },
  text: { color: colors.text, fontSize: 13, fontWeight: '700' },
  track: { width: 48, height: 4, borderRadius: 2, backgroundColor: colors.surfaceHigh, overflow: 'hidden' },
  fill: { height: '100%', backgroundColor: colors.accent },
});
