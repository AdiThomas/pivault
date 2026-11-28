import Ionicons from '@expo/vector-icons/Ionicons';
import { BlurView } from 'expo-blur';
import { Pressable, StyleSheet, Text, View } from 'react-native';
import { useSafeAreaInsets } from 'react-native-safe-area-context';

import { colors, radius, space, TAB_BAR_HEIGHT } from '../lib/theme';
import type { IconName } from './ui';

export interface BarAction {
  icon: IconName;
  label: string;
  onPress: () => void;
  destructive?: boolean;
  disabled?: boolean;
}

/** Floating action bar shown while items are selected; sits over the tab bar. */
export function SelectionBar({ actions, inTabs = true }: { actions: BarAction[]; inTabs?: boolean }) {
  const insets = useSafeAreaInsets();
  return (
    <View style={[styles.wrap, { bottom: (inTabs ? TAB_BAR_HEIGHT : 0) + insets.bottom + space(2) }]} pointerEvents="box-none">
      <BlurView tint="dark" intensity={90} style={styles.bar}>
        {actions.map((a) => {
          const color = a.disabled ? colors.border : a.destructive ? colors.danger : colors.text;
          return (
            <Pressable
              key={a.label}
              onPress={a.onPress}
              disabled={a.disabled}
              style={({ pressed }) => [styles.action, pressed && { opacity: 0.6 }]}
            >
              <Ionicons name={a.icon} size={22} color={color} />
              <Text style={[styles.label, { color }]}>{a.label}</Text>
            </Pressable>
          );
        })}
      </BlurView>
    </View>
  );
}

const styles = StyleSheet.create({
  wrap: { position: 'absolute', left: space(3), right: space(3), zIndex: 20 },
  bar: {
    flexDirection: 'row',
    justifyContent: 'space-around',
    borderRadius: radius.lg,
    overflow: 'hidden',
    paddingVertical: space(2.5),
    borderWidth: 1,
    borderColor: colors.border,
    backgroundColor: 'rgba(22,22,29,0.7)',
  },
  action: { alignItems: 'center', gap: 2, minWidth: 60 },
  label: { fontSize: 11, fontWeight: '600' },
});
