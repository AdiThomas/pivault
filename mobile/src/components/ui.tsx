import Ionicons from '@expo/vector-icons/Ionicons';
import { type ReactNode, useEffect, useRef } from 'react';
import {
  ActivityIndicator,
  Animated,
  Pressable,
  StyleSheet,
  Text,
  View,
  type StyleProp,
  type ViewStyle,
} from 'react-native';

import { colors, radius, space } from '../lib/theme';

export type IconName = keyof typeof Ionicons.glyphMap;

/** Pulsing placeholder block for loading states. */
export function Skeleton({ style }: { style?: StyleProp<ViewStyle> }) {
  const opacity = useRef(new Animated.Value(0.45)).current;
  useEffect(() => {
    const loop = Animated.loop(
      Animated.sequence([
        Animated.timing(opacity, { toValue: 0.9, duration: 700, useNativeDriver: true }),
        Animated.timing(opacity, { toValue: 0.45, duration: 700, useNativeDriver: true }),
      ]),
    );
    loop.start();
    return () => loop.stop();
  }, [opacity]);
  return <Animated.View style={[{ backgroundColor: colors.surfaceHigh, borderRadius: radius.sm, opacity }, style]} />;
}

export function SkeletonRows({ count = 6, height = 64 }: { count?: number; height?: number }) {
  return (
    <View style={{ gap: space(2), padding: space(4) }}>
      {Array.from({ length: count }, (_, i) => (
        <Skeleton key={i} style={{ height, borderRadius: radius.md }} />
      ))}
    </View>
  );
}

export function SkeletonGrid({ size, cols, rows = 6 }: { size: number; cols: number; rows?: number }) {
  return (
    <View style={{ flexDirection: 'row', flexWrap: 'wrap' }}>
      {Array.from({ length: cols * rows }, (_, i) => (
        <View key={i} style={{ width: size, height: size, padding: 1 }}>
          <Skeleton style={{ flex: 1, borderRadius: 0 }} />
        </View>
      ))}
    </View>
  );
}

export function EmptyState(props: {
  icon: IconName;
  title: string;
  text?: string;
  action?: { label: string; onPress: () => void };
  tone?: 'default' | 'error';
}) {
  const tint = props.tone === 'error' ? colors.danger : colors.accent;
  return (
    <View style={styles.empty}>
      <View style={[styles.emptyIcon, { backgroundColor: props.tone === 'error' ? colors.dangerSoft : colors.accentSoft }]}>
        <Ionicons name={props.icon} size={30} color={tint} />
      </View>
      <Text style={styles.emptyTitle}>{props.title}</Text>
      {props.text ? <Text style={styles.emptyText}>{props.text}</Text> : null}
      {props.action && (
        <Pressable onPress={props.action.onPress} style={({ pressed }) => [styles.emptyButton, pressed && { opacity: 0.8 }]}>
          <Text style={styles.emptyButtonText}>{props.action.label}</Text>
        </Pressable>
      )}
    </View>
  );
}

export function IconButton(props: {
  icon: IconName;
  onPress: () => void;
  primary?: boolean;
  color?: string;
  disabled?: boolean;
  size?: number;
  label?: string;
}) {
  return (
    <Pressable
      onPress={props.onPress}
      disabled={props.disabled}
      hitSlop={8}
      accessibilityLabel={props.label}
      style={({ pressed }) => [
        styles.iconButton,
        props.primary && { backgroundColor: colors.accent },
        (pressed || props.disabled) && { opacity: 0.55 },
      ]}
    >
      <Ionicons name={props.icon} size={props.size ?? 20} color={props.color ?? (props.primary ? '#fff' : colors.text)} />
    </Pressable>
  );
}

export function ProgressBar({ value, color, height = 6 }: { value: number; color?: string; height?: number }) {
  const pct = Math.min(100, Math.max(0, value * 100));
  return (
    <View style={{ height, borderRadius: height / 2, backgroundColor: colors.surfaceHigh, overflow: 'hidden' }}>
      <View style={{ width: `${pct}%`, height: '100%', borderRadius: height / 2, backgroundColor: color ?? colors.accent }} />
    </View>
  );
}

export function Card({ children, style }: { children: ReactNode; style?: StyleProp<ViewStyle> }) {
  return <View style={[styles.card, style]}>{children}</View>;
}

export function SectionTitle({ children, right }: { children: string; right?: ReactNode }) {
  return (
    <View style={styles.sectionRow}>
      <Text style={styles.sectionTitle}>{children}</Text>
      {right}
    </View>
  );
}

export function Chip(props: { label: string; active?: boolean; onPress: () => void; icon?: IconName }) {
  return (
    <Pressable
      onPress={props.onPress}
      style={({ pressed }) => [styles.chip, props.active && styles.chipActive, pressed && { opacity: 0.8 }]}
    >
      {props.icon && <Ionicons name={props.icon} size={14} color={props.active ? '#fff' : colors.textDim} />}
      <Text style={[styles.chipText, props.active && { color: '#fff' }]}>{props.label}</Text>
    </Pressable>
  );
}

export function PrimaryButton(props: {
  label: string;
  onPress: () => void;
  busy?: boolean;
  disabled?: boolean;
  tone?: 'accent' | 'danger' | 'neutral';
  icon?: IconName;
}) {
  const bg = props.tone === 'danger' ? colors.danger : props.tone === 'neutral' ? colors.surfaceHigh : colors.accent;
  return (
    <Pressable
      onPress={props.onPress}
      disabled={props.disabled || props.busy}
      style={({ pressed }) => [styles.primary, { backgroundColor: bg }, (pressed || props.disabled) && { opacity: 0.6 }]}
    >
      {props.busy ? (
        <ActivityIndicator color="#fff" />
      ) : (
        <View style={{ flexDirection: 'row', alignItems: 'center', gap: space(2) }}>
          {props.icon && <Ionicons name={props.icon} size={18} color="#fff" />}
          <Text style={styles.primaryText}>{props.label}</Text>
        </View>
      )}
    </Pressable>
  );
}

const styles = StyleSheet.create({
  empty: { alignItems: 'center', paddingHorizontal: space(10), paddingVertical: space(16), gap: space(2) },
  emptyIcon: { width: 64, height: 64, borderRadius: 32, alignItems: 'center', justifyContent: 'center', marginBottom: space(2) },
  emptyTitle: { color: colors.text, fontSize: 18, fontWeight: '700', textAlign: 'center' },
  emptyText: { color: colors.textDim, fontSize: 15, textAlign: 'center', lineHeight: 21 },
  emptyButton: {
    marginTop: space(3),
    backgroundColor: colors.accent,
    borderRadius: radius.md,
    paddingHorizontal: space(5),
    paddingVertical: space(3),
  },
  emptyButtonText: { color: '#fff', fontWeight: '700', fontSize: 15 },
  iconButton: {
    width: 38,
    height: 38,
    borderRadius: 19,
    backgroundColor: colors.surfaceHigh,
    alignItems: 'center',
    justifyContent: 'center',
  },
  card: {
    backgroundColor: colors.surface,
    borderRadius: radius.lg,
    padding: space(4),
    borderWidth: 1,
    borderColor: colors.border,
    gap: space(2),
  },
  sectionRow: {
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'space-between',
    marginTop: space(6),
    marginBottom: space(2),
    paddingHorizontal: space(1),
  },
  sectionTitle: { color: colors.textDim, fontSize: 13, fontWeight: '700', letterSpacing: 0.6, textTransform: 'uppercase' },
  chip: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: space(1),
    paddingHorizontal: space(3),
    paddingVertical: space(1.5),
    borderRadius: 999,
    backgroundColor: colors.surfaceHigh,
    borderWidth: 1,
    borderColor: colors.border,
  },
  chipActive: { backgroundColor: colors.accent, borderColor: colors.accent },
  chipText: { color: colors.textDim, fontSize: 14, fontWeight: '600' },
  primary: { borderRadius: radius.md, paddingVertical: space(3.5), alignItems: 'center', justifyContent: 'center' },
  primaryText: { color: '#fff', fontSize: 16, fontWeight: '700' },
});
