// Asset actions shared by Photos, Files, Search and Trash.
import type { QueryClient } from '@tanstack/react-query';
import * as DocumentPicker from 'expo-document-picker';
import * as Haptics from 'expo-haptics';
import * as ImagePicker from 'expo-image-picker';
import * as MediaLibrary from 'expo-media-library/legacy';
import * as Sharing from 'expo-sharing';
import { Alert } from 'react-native';

import { api, errorMessage } from './api';
import { enqueueDownload, enqueueUpload, waitFor } from './transfers';
import type { Asset, BulkAction, BulkOut } from './types';

const BULK_MAX = 500;

/** Run a bulk action in batches the server accepts and merge the results. */
export async function bulk(action: BulkAction, ids: string[], folderId?: string | null): Promise<BulkOut> {
  const out: BulkOut = { ok: 0, failed: [] };
  for (let i = 0; i < ids.length; i += BULK_MAX) {
    const r = await api.bulk(action, ids.slice(i, i + BULK_MAX), folderId);
    out.ok += r.ok;
    out.failed.push(...r.failed);
  }
  return out;
}

/** Bulk + haptics + a summary alert when some items failed. Returns true if anything worked. */
export async function bulkWithFeedback(
  action: BulkAction,
  ids: string[],
  folderId?: string | null,
): Promise<boolean> {
  try {
    const r = await bulk(action, ids, folderId);
    if (r.failed.length) {
      Haptics.notificationAsync(Haptics.NotificationFeedbackType.Warning);
      const reasons = [...new Set(r.failed.map((f) => f.reason))].slice(0, 3).join('\n');
      Alert.alert(`${r.failed.length} of ${ids.length} failed`, reasons);
    } else {
      Haptics.notificationAsync(
        action === 'delete' || action === 'purge'
          ? Haptics.NotificationFeedbackType.Warning
          : Haptics.NotificationFeedbackType.Success,
      );
    }
    return r.ok > 0;
  } catch (e) {
    Haptics.notificationAsync(Haptics.NotificationFeedbackType.Error);
    Alert.alert('Something went wrong', errorMessage(e));
    return false;
  }
}

export function invalidateAssets(qc: QueryClient) {
  for (const key of ['timeline', 'folder-assets', 'search', 'trash', 'stats', 'on-this-day']) {
    void qc.invalidateQueries({ queryKey: [key] });
  }
}

export function confirm(title: string, message: string, label: string, destructive = true): Promise<boolean> {
  return new Promise((resolve) => {
    Alert.alert(title, message, [
      { text: 'Cancel', style: 'cancel', onPress: () => resolve(false) },
      { text: label, style: destructive ? 'destructive' : 'default', onPress: () => resolve(true) },
    ]);
  });
}

/** Download the original through the transfer queue and return its local file URI. */
export async function localCopy(a: Asset): Promise<string> {
  const id = await enqueueDownload(a, 'viewer');
  const t = await waitFor(id);
  if (!t.dest_uri) throw new Error('Download has no file');
  return t.dest_uri;
}

export async function shareAsset(a: Asset): Promise<void> {
  const uri = await localCopy(a);
  // The share sheet previews the file and offers Save to Files, AirDrop, Save Image, etc.
  await Sharing.shareAsync(uri, { mimeType: a.mime, dialogTitle: a.original_name });
}

/** Save photos/videos to the iPhone's library (downloads go through the queue). */
export async function saveToPhotos(assets: Asset[]): Promise<number> {
  const perm = await MediaLibrary.requestPermissionsAsync(true);
  if (!perm.granted) throw new Error('Allow PiVault to add to Photos in iOS Settings');
  let saved = 0;
  for (const a of assets.filter((x) => x.kind !== 'file')) {
    await MediaLibrary.saveToLibraryAsync(await localCopy(a));
    saved++;
  }
  return saved;
}

/** Pick documents from the Files app and queue them for upload. Returns how many were queued. */
export async function uploadFromFiles(folderId: string | null): Promise<number> {
  const result = await DocumentPicker.getDocumentAsync({ multiple: true, copyToCacheDirectory: true });
  if (result.canceled) return 0;
  for (const f of result.assets) {
    await enqueueUpload({
      uri: f.uri,
      name: f.name,
      mime: f.mimeType,
      size: f.size,
      folderId,
      origin: 'files',
      takeOwnership: true,
    });
  }
  return result.assets.length;
}

/** Pick photos/videos with the system picker (no library permission needed) and queue them. */
export async function uploadFromPhotos(folderId: string | null): Promise<number> {
  const result = await ImagePicker.launchImageLibraryAsync({
    mediaTypes: ['images', 'videos'],
    allowsMultipleSelection: true,
    selectionLimit: 0,
    quality: 1,
    exif: false,
    // Keep the original bytes (HEIC stays HEIC) instead of transcoding to JPEG.
    preferredAssetRepresentationMode: ImagePicker.UIImagePickerPreferredAssetRepresentationMode.Current,
    videoExportPreset: ImagePicker.VideoExportPreset.Passthrough,
  });
  if (result.canceled) return 0;
  for (const a of result.assets) {
    const name = a.fileName ?? a.uri.split('/').pop() ?? `photo-${Date.now()}.jpg`;
    await enqueueUpload({
      uri: a.uri,
      name,
      mime: a.mimeType,
      size: a.fileSize,
      folderId,
      origin: 'photos',
      takeOwnership: true,
    });
  }
  return result.assets.length;
}
