// Getting a confirm token for destructive Pi actions (reboot, shutdown).
//
// Design: the server only issues a confirm token for the account *password*
// (POST /api/pi/confirm {password}). Face ID proves to the phone that the owner is
// holding it, but it produces nothing the server can verify, so Face ID alone can never
// mint a token. Instead:
//   1. The first time, the user types the password. If the server accepts it and Face ID is
//      turned on, we keep the password in the iOS Keychain (expo-secure-store, this device
//      only, available only while unlocked).
//   2. Next time, Face ID (expo-local-authentication) unlocks that stored password, and we
//      send it to /pi/confirm exactly as if it had been typed.
//   3. If biometrics are missing, not enrolled, cancelled or fail, or the stored password is
//      rejected (it was changed), we fall back to asking for the password again.
// The token itself is short-lived (expires_in) and is never stored.
import * as LocalAuthentication from 'expo-local-authentication';
import * as SecureStore from 'expo-secure-store';
import { Alert } from 'react-native';

import { api, ApiError } from './api';
import { kv } from './ledger';

const PW_KEY = 'pivault.confirm-password';
const PREF_KEY = 'faceid';
const STORE_OPTS: SecureStore.SecureStoreOptions = {
  keychainAccessible: SecureStore.WHEN_UNLOCKED_THIS_DEVICE_ONLY,
};

export function faceIdEnabled(): boolean {
  return kv.get<boolean>(PREF_KEY, true);
}

export async function setFaceIdEnabled(on: boolean) {
  kv.set(PREF_KEY, on);
  if (!on) await forgetStoredPassword();
}

export async function forgetStoredPassword() {
  await SecureStore.deleteItemAsync(PW_KEY, STORE_OPTS).catch(() => {});
}

export async function biometricInfo(): Promise<{ available: boolean; label: string }> {
  try {
    const [hw, enrolled, types] = await Promise.all([
      LocalAuthentication.hasHardwareAsync(),
      LocalAuthentication.isEnrolledAsync(),
      LocalAuthentication.supportedAuthenticationTypesAsync(),
    ]);
    const face = types.includes(LocalAuthentication.AuthenticationType.FACIAL_RECOGNITION);
    return { available: hw && enrolled, label: face ? 'Face ID' : 'Touch ID' };
  } catch {
    return { available: false, label: 'Face ID' };
  }
}

function askPassword(message: string): Promise<string | null> {
  return new Promise((resolve) => {
    Alert.prompt(
      'Confirm with password',
      message,
      [
        { text: 'Cancel', style: 'cancel', onPress: () => resolve(null) },
        { text: 'Confirm', style: 'destructive', onPress: (value?: string) => resolve(value?.length ? value : null) },
      ],
      'secure-text',
    );
  });
}

async function storedPasswordViaBiometrics(reason: string): Promise<string | null> {
  if (!faceIdEnabled()) return null;
  const stored = await SecureStore.getItemAsync(PW_KEY, STORE_OPTS).catch(() => null);
  if (!stored) return null;
  const bio = await biometricInfo();
  if (!bio.available) return null;
  const res = await LocalAuthentication.authenticateAsync({
    promptMessage: reason,
    cancelLabel: 'Use password',
    disableDeviceFallback: true,
  });
  return res.success ? stored : null;
}

/**
 * Returns a confirm token, or null if the user backed out.
 * Throws for anything other than a wrong password (network, 503, ...).
 */
export async function getConfirmToken(reason: string): Promise<string | null> {
  const viaBio = await storedPasswordViaBiometrics(reason);
  if (viaBio) {
    try {
      return (await api.pi.confirm(viaBio)).confirm_token;
    } catch (e) {
      if (!(e instanceof ApiError) || (e.status !== 401 && e.status !== 403)) throw e;
      await forgetStoredPassword(); // password changed since it was saved
    }
  }

  let message = `Enter your PiVault password to ${reason.toLowerCase()}.`;
  for (let attempt = 0; attempt < 3; attempt++) {
    const pw = await askPassword(message);
    if (!pw) return null;
    try {
      const { confirm_token } = await api.pi.confirm(pw);
      if (faceIdEnabled() && (await biometricInfo()).available) {
        await SecureStore.setItemAsync(PW_KEY, pw, STORE_OPTS).catch(() => {});
      }
      return confirm_token;
    } catch (e) {
      if (e instanceof ApiError && (e.status === 401 || e.status === 403)) {
        message = 'Wrong password. Try again.';
        continue;
      }
      throw e;
    }
  }
  return null;
}
