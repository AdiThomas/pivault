// Getting a confirm token for destructive Pi actions (reboot, shutdown).
//
// Design: the server only issues a confirm token for the account *password*
// (POST /api/pi/confirm {password}). Face ID proves to the phone that the owner is
// holding it, but it produces nothing the server can verify, so Face ID alone can never
// mint a token. Instead:
//   1. The first time, the user types the password. If the server accepts it, Face ID is
//      turned on and the Keychain can protect it with biometrics, we store it with
//      expo-secure-store `requireAuthentication: true` (iOS access control
//      `biometryCurrentSet`, this device only, only with a passcode set). iOS itself then
//      demands Face ID before handing the value back; enrolling a new face invalidates it.
//   2. Next time, reading it triggers the Face ID prompt, and we send it to /pi/confirm
//      exactly as if it had been typed.
//   3. If biometric protection isn't available, the password is never stored: we ask for it
//      each time. That includes Expo Go, which lacks NSFaceIDUsageDescription for
//      expo-secure-store, so `requireAuthentication` can't be used there.
//   4. If the prompt is cancelled or fails, or the stored password is rejected (it was
//      changed), we fall back to asking for the password.
// The token itself is short-lived (expires_in) and is never stored.
import Constants, { ExecutionEnvironment } from 'expo-constants';
import * as LocalAuthentication from 'expo-local-authentication';
import * as SecureStore from 'expo-secure-store';
import { Alert } from 'react-native';

import { api, ApiError } from './api';
import { kv } from './ledger';

// New key: values written by older builds (no biometric protection) live under the old one
// and are deleted, never read.
const PW_KEY = 'pivault.confirm-password.bio';
const LEGACY_PW_KEY = 'pivault.confirm-password';
const LEGACY_OPTS: SecureStore.SecureStoreOptions = {
  keychainAccessible: SecureStore.WHEN_UNLOCKED_THIS_DEVICE_ONLY,
};
const PREF_KEY = 'faceid';

function protectedOpts(prompt?: string): SecureStore.SecureStoreOptions {
  return {
    requireAuthentication: true,
    keychainAccessible: SecureStore.WHEN_PASSCODE_SET_THIS_DEVICE_ONLY,
    ...(prompt ? { authenticationPrompt: prompt } : {}),
  };
}

/** Running inside the Expo Go app (not a development or release build). */
export const IN_EXPO_GO = Constants.executionEnvironment === ExecutionEnvironment.StoreClient;

/** Whether the password can be kept behind Face ID / passcode in the Keychain. */
export function canProtectPassword(): boolean {
  if (IN_EXPO_GO) return false;
  try {
    return SecureStore.canUseBiometricAuthentication();
  } catch {
    return false;
  }
}

/** One line for the confirm sheet when the password can't be remembered, else null. */
export function passwordStorageNote(label: string): string | null {
  if (!IN_EXPO_GO) return null;
  return `${label} isn't available in Expo Go, so you'll type your password each time.`;
}

export function faceIdEnabled(): boolean {
  return kv.get<boolean>(PREF_KEY, true);
}

export async function setFaceIdEnabled(on: boolean) {
  kv.set(PREF_KEY, on);
  if (!on) await forgetStoredPassword();
}

export async function forgetStoredPassword() {
  await SecureStore.deleteItemAsync(LEGACY_PW_KEY, LEGACY_OPTS).catch(() => {});
  await SecureStore.deleteItemAsync(PW_KEY, protectedOpts()).catch(() => {});
}

// Remove any password an older build stored without biometric protection.
void SecureStore.deleteItemAsync(LEGACY_PW_KEY, LEGACY_OPTS).catch(() => {});

export async function biometricInfo(): Promise<{ available: boolean; label: string }> {
  try {
    const [hw, enrolled, types] = await Promise.all([
      LocalAuthentication.hasHardwareAsync(),
      LocalAuthentication.isEnrolledAsync(),
      LocalAuthentication.supportedAuthenticationTypesAsync(),
    ]);
    const face = types.includes(LocalAuthentication.AuthenticationType.FACIAL_RECOGNITION);
    return { available: hw && enrolled && canProtectPassword(), label: face ? 'Face ID' : 'Touch ID' };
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
  if (!faceIdEnabled() || !canProtectPassword()) return null;
  try {
    // iOS shows the Face ID / passcode prompt itself before releasing the value.
    return await SecureStore.getItemAsync(PW_KEY, protectedOpts(reason));
  } catch {
    return null; // cancelled, failed, locked out, or biometrics changed
  }
}

async function rememberPassword(pw: string) {
  if (!faceIdEnabled() || !canProtectPassword()) return;
  // Delete first: on iOS, overwriting an existing protected item asks for Face ID again.
  await SecureStore.deleteItemAsync(PW_KEY, protectedOpts()).catch(() => {});
  await SecureStore.setItemAsync(PW_KEY, pw, protectedOpts()).catch(() => {});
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
      await rememberPassword(pw);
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
