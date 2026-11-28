import * as BackgroundTask from 'expo-background-task';
import * as FileSystem from 'expo-file-system/legacy';
import * as MediaLibrary from 'expo-media-library/legacy';
import * as Network from 'expo-network';
import * as TaskManager from 'expo-task-manager';
import { create } from 'zustand';

import { api, freshSession, OutOfSpaceError, refreshTokens } from './api';
import { getSession } from './auth';
import { mimeFromName } from './format';
import { getSettings, ledger, setSettings } from './ledger';
import { clearOutOfSpace, markOutOfSpace, OUT_OF_SPACE_MESSAGE } from './space';
import { enqueueUpload, hasPendingBackup } from './transfers';
import { TUS_THRESHOLD } from './tus';

export const BACKUP_TASK = 'pivault-backup';
const PAGE = 200;

export interface BackupProgress {
  running: boolean;
  phase: 'idle' | 'scanning' | 'uploading' | 'done' | 'error' | 'no-space';
  uploaded: number;
  queued: number;
  message?: string;
  lastRunAt?: number;
}

export const useBackup = create<BackupProgress>(() => ({
  running: false,
  phase: 'idle',
  uploaded: 0,
  queued: 0,
}));

let active: Promise<void> | null = null;

/**
 * One backup pass. Safe to call from the UI and the background task; overlapping calls share a
 * run. Does nothing until the user has turned backup on from the Backup tab (backupEnabled).
 */
export function runBackup(opts: { maxUploads?: number } = {}): Promise<void> {
  active ??= doBackup(opts).finally(() => {
    active = null;
  });
  return active;
}

async function doBackup({ maxUploads = Infinity }: { maxUploads?: number }) {
  const set = useBackup.setState;
  const session = await getSession();
  if (!session?.deviceId) return;
  const settings = getSettings();
  if (!settings.backupEnabled) return;

  if (settings.wifiOnly) {
    const net = await Network.getNetworkStateAsync();
    if (net.type !== Network.NetworkStateType.WIFI) {
      set({ phase: 'idle', message: 'Waiting for Wi-Fi' });
      return;
    }
  }
  const perm = await MediaLibrary.getPermissionsAsync();
  if (!perm.granted) {
    set({ phase: 'error', message: 'Photo access not granted' });
    return;
  }

  set({ running: true, phase: 'scanning', uploaded: 0, queued: 0, message: undefined });
  try {
    // Don't start a pass the Pi will refuse. If stats can't be fetched, just try.
    const stats = await api.stats().catch(() => null);
    if (stats?.low_space) {
      set({ phase: 'no-space', running: false, message: 'Pi is almost out of space; backup paused' });
      return;
    }

    let after: string | undefined;
    let uploaded = 0;
    const mediaType = settings.includeVideos
      ? [MediaLibrary.MediaType.photo, MediaLibrary.MediaType.video]
      : [MediaLibrary.MediaType.photo];

    // Newest first, so recent photos are safe soonest.
    while (uploaded < maxUploads) {
      const page = await MediaLibrary.getAssetsAsync({
        first: PAGE,
        after,
        mediaType,
        sortBy: [[MediaLibrary.SortBy.creationTime, false]],
      });
      const known = ledger.has(page.assets.map((a) => a.id));
      // Large videos handed to the transfer queue are in flight: don't queue them twice.
      const inQueue = hasPendingBackup(page.assets.map((a) => a.id));
      const unknown = page.assets.filter((a) => !known.has(a.id) && !inQueue.has(a.id));
      if (unknown.length) {
        // Ask the server which of these it already has: after reinstalling or logging out and
        // back in, the same device name maps to the same device id, so earlier uploads count.
        const { missing } = await api.check(session.deviceId, unknown.map((a) => a.id));
        const missingSet = new Set(missing);
        for (const a of unknown) if (!missingSet.has(a.id)) ledger.add(a.id, null);
        const todo = unknown.filter((a) => missingSet.has(a.id));
        set((s) => ({ phase: 'uploading', queued: s.queued + todo.length }));

        for (const asset of todo) {
          if (uploaded >= maxUploads) break;
          if (await uploadOne(asset, session.deviceId)) {
            uploaded++;
            set({ uploaded });
          }
        }
      }
      if (!page.hasNextPage) break;
      after = page.endCursor;
    }
    set({ phase: 'done', running: false, lastRunAt: Date.now() });
  } catch (e) {
    if (e instanceof OutOfSpaceError) {
      markOutOfSpace();
      set({ phase: 'no-space', running: false, message: OUT_OF_SPACE_MESSAGE, lastRunAt: Date.now() });
      return;
    }
    set({ phase: 'error', running: false, message: e instanceof Error ? e.message : String(e) });
  }
}

async function uploadOne(asset: MediaLibrary.Asset, deviceId: string, retry = true): Promise<boolean> {
  // localUri points at the real file; iCloud-only items get downloaded first.
  const info = await MediaLibrary.getAssetInfoAsync(asset, { shouldDownloadFromNetwork: true });
  if (!info.localUri) return false;
  const session = await freshSession();
  if (!session) return false;

  // Big videos go through the persistent queue: resumable tus chunks, visible in Transfers,
  // and they survive the app being killed. The queue marks the ledger when they finish.
  const info2 = await FileSystem.getInfoAsync(info.localUri);
  const size = info2.exists && !info2.isDirectory ? info2.size : 0;
  if (size > TUS_THRESHOLD) {
    await enqueueUpload({
      uri: info.localUri,
      name: asset.filename,
      mime: mimeFromName(asset.filename),
      size,
      origin: 'backup',
      mediaId: asset.id,
      deviceAssetId: asset.id,
      takenAt: new Date(asset.creationTime).toISOString(),
    });
    return true;
  }

  const res = await FileSystem.uploadAsync(`${session.serverUrl}/api/assets`, info.localUri, {
    httpMethod: 'POST',
    uploadType: FileSystem.FileSystemUploadType.MULTIPART,
    fieldName: 'file',
    mimeType: mimeFromName(asset.filename),
    parameters: {
      device_id: deviceId,
      device_asset_id: asset.id,
      created_at: new Date(asset.creationTime).toISOString(),
    },
    headers: { Authorization: `Bearer ${session.accessToken}` },
    // Keeps transferring if the app is suspended mid-upload.
    sessionType: FileSystem.FileSystemSessionType.BACKGROUND,
  });

  if (res.status === 401 && retry && (await refreshTokens())) {
    return uploadOne(asset, deviceId, false);
  }
  if (res.status === 507) throw new OutOfSpaceError(); // stops the whole pass
  if (res.status === 201) {
    const body = JSON.parse(res.body) as { asset: { id: string } };
    ledger.add(asset.id, body.asset.id);
    clearOutOfSpace();
    return true;
  }
  console.warn(`upload failed for ${asset.filename}: ${res.status} ${res.body}`);
  return false;
}

// ---- background task: iOS decides when this runs (often overnight while charging) ----

TaskManager.defineTask(BACKUP_TASK, async () => {
  try {
    const s = getSettings();
    if (!s.backupEnabled || !s.background) return BackgroundTask.BackgroundTaskResult.Success;
    // iOS gives background tasks a few minutes at most, so keep each run small.
    await runBackup({ maxUploads: 25 });
    return BackgroundTask.BackgroundTaskResult.Success;
  } catch {
    return BackgroundTask.BackgroundTaskResult.Failed;
  }
});

/** Turn backup on (the user tapped "Start backup") and run a pass now. */
export function startBackup(): Promise<void> {
  const s = getSettings();
  setSettings({ ...s, backupEnabled: true });
  clearOutOfSpace();
  syncBackgroundRegistration(s.background).catch(() => {});
  return runBackup();
}

/** Register the background task only when backup is turned on and background runs are allowed. */
export async function syncBackgroundRegistration(background: boolean) {
  const enabled = background && getSettings().backupEnabled;
  const registered = await TaskManager.isTaskRegisteredAsync(BACKUP_TASK);
  if (enabled && !registered) {
    await BackgroundTask.registerTaskAsync(BACKUP_TASK, { minimumInterval: 60 });
  } else if (!enabled && registered) {
    await BackgroundTask.unregisterTaskAsync(BACKUP_TASK);
  }
}
