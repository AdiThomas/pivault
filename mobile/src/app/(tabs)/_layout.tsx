import Ionicons from '@expo/vector-icons/Ionicons';
import { BlurView } from 'expo-blur';
import { Redirect, Tabs } from 'expo-router';
import { useEffect } from 'react';
import { AppState, type ColorValue, StyleSheet } from 'react-native';

import { useAuth } from '../../lib/auth';
import { runBackup, syncBackgroundRegistration } from '../../lib/backup';
import { getSettings } from '../../lib/ledger';
import { colors } from '../../lib/theme';

type IconName = keyof typeof Ionicons.glyphMap;
const icon =
  (name: IconName) =>
  ({ color, size }: { color: ColorValue; size: number }) => (
    <Ionicons name={name} color={color as string} size={size} />
  );

export default function TabsLayout() {
  const session = useAuth((s) => s.session);

  useEffect(() => {
    if (!session) return;
    syncBackgroundRegistration(getSettings().background).catch(() => {});
    // Opening the app is the most reliable backup trigger on iOS.
    runBackup().catch(() => {});
    const sub = AppState.addEventListener('change', (state) => {
      if (state === 'active') runBackup().catch(() => {});
    });
    return () => sub.remove();
  }, [session]);

  if (!session) return <Redirect href="/login" />;

  return (
    <Tabs
      screenOptions={{
        headerShown: false,
        tabBarActiveTintColor: colors.accent,
        tabBarInactiveTintColor: colors.textDim,
        tabBarStyle: { position: 'absolute', borderTopColor: colors.border },
        tabBarBackground: () => <BlurView tint="dark" intensity={80} style={StyleSheet.absoluteFill} />,
      }}
    >
      <Tabs.Screen name="index" options={{ title: 'Photos', tabBarIcon: icon('images') }} />
      <Tabs.Screen name="files" options={{ title: 'Files', tabBarIcon: icon('folder') }} />
      <Tabs.Screen name="backup" options={{ title: 'Backup', tabBarIcon: icon('cloud-upload') }} />
      <Tabs.Screen name="settings" options={{ title: 'Settings', tabBarIcon: icon('settings') }} />
    </Tabs>
  );
}
