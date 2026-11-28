import '../lib/backup'; // registers the background task definition at startup

import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { Stack } from 'expo-router';
import { StatusBar } from 'expo-status-bar';
import { useEffect } from 'react';
import { ActivityIndicator, View } from 'react-native';
import { GestureHandlerRootView } from 'react-native-gesture-handler';

import { invalidateAssets } from '../lib/actions';
import { useAuth } from '../lib/auth';
import { colors } from '../lib/theme';
import { onTransferDone } from '../lib/transfers';

const queryClient = new QueryClient({
  defaultOptions: { queries: { staleTime: 30_000, retry: 1 } },
});

// A finished upload changes what the server has: refresh the lists that show it.
onTransferDone((t) => {
  if (t.kind === 'upload') {
    invalidateAssets(queryClient);
    void queryClient.invalidateQueries({ queryKey: ['folders'] });
  }
});

export default function RootLayout() {
  const { loaded, load } = useAuth();

  useEffect(() => {
    load();
  }, [load]);

  if (!loaded) {
    return (
      <View style={{ flex: 1, backgroundColor: colors.bg, justifyContent: 'center' }}>
        <ActivityIndicator color={colors.accent} />
      </View>
    );
  }

  return (
    <GestureHandlerRootView style={{ flex: 1, backgroundColor: colors.bg }}>
      <QueryClientProvider client={queryClient}>
        <StatusBar style="light" />
        <Stack
          screenOptions={{
            headerShown: false,
            contentStyle: { backgroundColor: colors.bg },
          }}
        >
          <Stack.Screen name="(tabs)" />
          <Stack.Screen name="login" options={{ animation: 'fade' }} />
          <Stack.Screen name="asset/[id]" options={{ presentation: 'fullScreenModal', animation: 'fade' }} />
          <Stack.Screen name="transfers" options={{ presentation: 'modal' }} />
          <Stack.Screen name="search" options={{ animation: 'fade_from_bottom' }} />
          <Stack.Screen name="trash" />
          <Stack.Screen name="pi-logs" />
        </Stack>
      </QueryClientProvider>
    </GestureHandlerRootView>
  );
}
