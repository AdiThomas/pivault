import * as SecureStore from 'expo-secure-store';
import { create } from 'zustand';

const KEY = 'pivault.session';

export interface Session {
  serverUrl: string; // e.g. https://pivault.tail1234.ts.net
  accessToken: string;
  refreshToken: string;
  deviceId: string | null;
}

interface AuthState {
  session: Session | null;
  loaded: boolean;
  load: () => Promise<void>;
  save: (s: Session) => Promise<void>;
  clear: () => Promise<void>;
}

// Tokens live in the iOS Keychain via SecureStore, never in plain storage.
export const useAuth = create<AuthState>((set) => ({
  session: null,
  loaded: false,
  load: async () => {
    const raw = await SecureStore.getItemAsync(KEY);
    set({ session: raw ? (JSON.parse(raw) as Session) : null, loaded: true });
  },
  save: async (session) => {
    await SecureStore.setItemAsync(KEY, JSON.stringify(session));
    set({ session });
  },
  clear: async () => {
    await SecureStore.deleteItemAsync(KEY);
    set({ session: null });
  },
}));

/** Works outside React (background task): reads the store, loading it from the Keychain if needed. */
export async function getSession(): Promise<Session | null> {
  const state = useAuth.getState();
  if (!state.loaded) await state.load();
  return useAuth.getState().session;
}
