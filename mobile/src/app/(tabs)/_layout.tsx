import Ionicons from '@expo/vector-icons/Ionicons';
import { BlurView } from 'expo-blur';
import { Redirect, Tabs } from 'expo-router';
import { useEffect } from 'react';
import { AppState, type ColorValue, StyleSheet, View } from 'react-native';
import { useSafeAreaInsets } from 'react-native-safe-area-context';

import { TransferPill } from '../../components/TransferPill';

import { startTokenKeeper } from '../../lib/api';
import { useAuth } from '../../lib/auth';
import { runBackup, syncBackgroundRegistration } from '../../lib/backup';
import { getSettings } from '../../lib/ledger';
import { colors, space, TAB_BAR_HEIGHT } from '../../lib/theme';
import { startTransfers } from '../../lib/transfers';

type IconName = keyof typeof Ionicons.glyphMap;
const icon =
  (name: IconName) =>
  ({ color, size }: { color: ColorValue; size: number }) => (
    <Ionicons name={name} color={color as string} size={size} />
  );

export default function TabsLayout() {
  // A boolean, not the session object: token refreshes replace the object and must not
  // re-run the effect below (which would kick off another backup pass every 15 minutes).
  const session = useAuth((s) => s.session !== null);
  const insets = useSafeAreaInsets();

  useEffect(() => {
    if (!session) return;
    // Refreshes the access token ~60 s before it expires while the app is in the foreground.
    const stopKeeper = startTokenKeeper();
    // Resume anything interrupted last time (uploads continue from the server's tus offset).
    startTransfers();
    syncBackgroundRegistration(getSettings().background).catch(() => {});
    // Opening the app is the most reliable backup trigger on iOS. runBackup is a no-op until
    // the user has tapped "Start backup" on the Backup tab once.
    runBackup().catch(() => {});
    const sub = AppState.addEventListener('change', (state) => {
      if (state === 'active') {
        startTransfers();
        runBackup().catch(() => {});
      }
    });
    return () => {
      sub.remove();
      stopKeeper();
    };
  }, [session]);

  if (!session) return <Redirect href="/login" />;

  return (
    <View style={{ flex: 1 }}>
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
      <Tabs.Screen name="pi" options={{ title: 'Pi', tabBarIcon: icon('hardware-chip') }} />
      <Tabs.Screen name="settings" options={{ title: 'Settings', tabBarIcon: icon('settings') }} />
    </Tabs>
    <TransferPill bottom={TAB_BAR_HEIGHT + insets.bottom + space(3)} />
    </View>
  );
}
