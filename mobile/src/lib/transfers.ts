// Persistent transfer queue for uploads and downloads (expo-sqlite).
//
// Every transfer is a row, so the queue survives the app being killed: on the next launch
// interrupted rows go back to "queued" and resume. Uploads over TUS_THRESHOLD use tus and
// continue from the server's offset (HEAD); smaller ones are a single multipart POST.
// Downloads use the legacy DownloadResumable, which can resume from saved resume data
// after a pause.
import * as FS from 'expo-file-system/legacy';
import * as MediaLibrary from 'expo-media-library/legacy';
import { create } from 'zustand';

import { authedSource, refreshTokens } from './api';
import { getSession } from './auth';
import { mimeFromName } from './format';
import { db, ledger } from './ledger';
import {
  AbortedError,
  type Cancellable,
  CHUNK_SIZE,
  TusGoneError,
  TUS_THRESHOLD,
  tusCreate,
  tusOffset,
  tusPatch,
  tusTerminate,
  writeChunk,
} from './tus';
import type { Asset } from './types';

export type TransferKind = 'upload' | 'download';
export type TransferStatus = 'queued' | 'running' | 'paused' | 'failed' | 'done' | 'canceled';
export type TransferOrigin = 'files' | 'photos' | 'backup' | 'viewer';

export interface Transfer {
  id: string;
  kind: TransferKind;
  status: TransferStatus;
  origin: TransferOrigin;
  name: string;
  mime: string;
  size: number;
  bytes_done: number;
  source_uri: string | null; // upload source (file://)
  media_id: string | null; // MediaLibrary asset id, to re-resolve the source after a restart
  owns_source: number; // 1 = source is our private copy; delete it when finished
  dest_uri: string | null; // download destination
  asset_id: string | null; // download: server asset; upload: resulting asset
  folder_id: string | null;
  device_asset_id: string | null;
  taken_at: string | null;
  tus_url: string | null;
  resume_data: string | null;
  error: string | null;
  created: number;
  updated: number;
}

db.execSync(`
  CREATE TABLE IF NOT EXISTS transfers (
    id TEXT PRIMARY KEY NOT NULL,
    kind TEXT NOT NULL,
    status TEXT NOT NULL,
    origin TEXT NOT NULL,
    name TEXT NOT NULL,
    mime TEXT NOT NULL,
    size INTEGER NOT NULL DEFAULT 0,
    bytes_done INTEGER NOT NULL DEFAULT 0,
    source_uri TEXT,
    media_id TEXT,
    owns_source INTEGER NOT NULL DEFAULT 0,
    dest_uri TEXT,
    asset_id TEXT,
    folder_id TEXT,
    device_asset_id TEXT,
    taken_at TEXT,
    tus_url TEXT,
    resume_data TEXT,
    error TEXT,
    created INTEGER NOT NULL,
    updated INTEGER NOT NULL
  );
  CREATE INDEX IF NOT EXISTS transfers_status ON transfers (status, created);
`);

const MAX_PARALLEL = 2;
const ROOT = `${FS.documentDirectory ?? ''}transfers/`;

// ---------- store ----------

interface TransferState {
  items: Transfer[];
}

export const useTransfers = create<TransferState>(() => ({ items: [] }));

function loadAll(): Transfer[] {
  return db.getAllSync<Transfer>(
    `SELECT * FROM transfers
     ORDER BY CASE status WHEN 'running' THEN 0 WHEN 'queued' THEN 1 WHEN 'paused' THEN 2 WHEN 'failed' THEN 3 ELSE 4 END,
              created DESC
     LIMIT 400`,
  );
}

function reload() {
  const live = new Map(useTransfers.getState().items.map((t) => [t.id, t.bytes_done]));
  useTransfers.setState({
    items: loadAll().map((t) => (t.status === 'running' ? { ...t, bytes_done: Math.max(t.bytes_done, live.get(t.id) ?? 0) } : t)),
  });
}

function patch(id: string, fields: Partial<Transfer>) {
  const keys = Object.keys(fields) as (keyof Transfer)[];
  if (!keys.length) return;
  const sets = keys.map((k) => `${k} = ?`).join(', ');
  const values = keys.map((k) => fields[k] as string | number | null);
  db.runSync(`UPDATE transfers SET ${sets}, updated = ? WHERE id = ?`, [...values, Date.now(), id]);
  reload();
}

function get(id: string): Transfer | null {
  return db.getFirstSync<Transfer>('SELECT * FROM transfers WHERE id = ?', [id]);
}

// Progress ticks arrive many times a second: keep them in memory and flush to the store
// at most every 250 ms, and to SQLite only at chunk boundaries.
const pendingProgress = new Map<string, number>();
let flushTimer: ReturnType<typeof setTimeout> | null = null;
function progress(id: string, bytes: number) {
  pendingProgress.set(id, bytes);
  flushTimer ??= setTimeout(() => {
    flushTimer = null;
    const updates = new Map(pendingProgress);
    pendingProgress.clear();
    useTransfers.setState((s) => ({
      items: s.items.map((t) => (updates.has(t.id) ? { ...t, bytes_done: updates.get(t.id) ?? t.bytes_done } : t)),
    }));
  }, 250);
}

// ---------- events ----------

type DoneListener = (t: Transfer) => void;
const doneListeners = new Set<DoneListener>();
export function onTransferDone(fn: DoneListener): () => void {
  doneListeners.add(fn);
  return () => doneListeners.delete(fn);
}

const waiters = new Map<string, { resolve: (t: Transfer) => void; reject: (e: Error) => void }[]>();
/** Resolves when the transfer finishes; rejects if it fails or is cancelled. */
export function waitFor(id: string): Promise<Transfer> {
  const t = get(id);
  if (t?.status === 'done') return Promise.resolve(t);
  if (!t || t.status === 'failed' || t.status === 'canceled') {
    return Promise.reject(new Error(t?.error ?? (t ? 'Transfer was cancelled' : 'Transfer missing')));
  }
  return new Promise((resolve, reject) => {
    waiters.set(id, [...(waiters.get(id) ?? []), { resolve, reject }]);
  });
}
function settle(id: string, t: Transfer | null, err?: Error) {
  const list = waiters.get(id);
  waiters.delete(id);
  for (const w of list ?? []) (err || !t ? w.reject(err ?? new Error('Transfer missing')) : w.resolve(t));
}

// ---------- helpers ----------

function uid(): string {
  return `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`;
}

function safeName(name: string): string {
  return name.replace(/[/\\:\0]/g, '_').trim() || 'file';
}

async function ensureDir(path: string) {
  const info = await FS.getInfoAsync(path);
  if (!info.exists) await FS.makeDirectoryAsync(path, { intermediates: true });
}

async function fileSize(uri: string): Promise<number | null> {
  try {
    const info = await FS.getInfoAsync(uri);
    return info.exists && !info.isDirectory ? info.size : null;
  } catch {
    return null;
  }
}

async function removeQuietly(uri: string | null) {
  if (!uri) return;
  try {
    await FS.deleteAsync(uri, { idempotent: true });
  } catch {
    // ignore
  }
}

function dirOf(uri: string): string {
  return uri.slice(0, uri.lastIndexOf('/') + 1);
}

// ---------- enqueue ----------

export interface UploadInput {
  uri: string;
  name: string;
  mime?: string | null;
  size?: number | null;
  folderId?: string | null;
  origin: TransferOrigin;
  /** Move the file into the app's private transfer folder (for picker temp files). */
  takeOwnership?: boolean;
  mediaId?: string | null;
  deviceAssetId?: string | null;
  takenAt?: string | null;
}

export async function enqueueUpload(input: UploadInput): Promise<string> {
  const id = uid();
  const name = safeName(input.name);
  let source = input.uri;
  let owns = 0;
  if (input.takeOwnership) {
    // Picker results live in caches iOS may purge; keep our own copy until the upload is done.
    // The folder is per-transfer so the multipart filename stays the original name.
    const dir = `${ROOT}${id}/`;
    await ensureDir(dir);
    const dest = `${dir}${name}`;
    try {
      await FS.moveAsync({ from: input.uri, to: dest });
    } catch {
      await FS.copyAsync({ from: input.uri, to: dest });
    }
    source = dest;
    owns = 1;
  }
  const size = input.size ?? (await fileSize(source)) ?? 0;
  const now = Date.now();
  db.runSync(
    `INSERT INTO transfers (id, kind, status, origin, name, mime, size, bytes_done, source_uri, media_id, owns_source,
       folder_id, device_asset_id, taken_at, created, updated)
     VALUES (?, 'upload', 'queued', ?, ?, ?, ?, 0, ?, ?, ?, ?, ?, ?, ?, ?)`,
    [
      id,
      input.origin,
      name,
      input.mime || mimeFromName(name),
      size,
      source,
      input.mediaId ?? null,
      owns,
      input.folderId ?? null,
      input.deviceAssetId ?? null,
      input.takenAt ?? null,
      now,
      now,
    ],
  );
  reload();
  pump();
  return id;
}

/** Queue a download of an asset's original. Reuses a finished download whose file still exists. */
export async function enqueueDownload(asset: Asset, origin: TransferOrigin = 'files'): Promise<string> {
  const existing = db.getFirstSync<Transfer>(
    "SELECT * FROM transfers WHERE kind = 'download' AND asset_id = ? AND status IN ('queued','running','paused','done') ORDER BY created DESC",
    [asset.id],
  );
  if (existing) {
    if (existing.status !== 'done') return existing.id;
    if (existing.dest_uri && (await fileSize(existing.dest_uri)) !== null) return existing.id;
    db.runSync('DELETE FROM transfers WHERE id = ?', [existing.id]);
  }
  const id = uid();
  const now = Date.now();
  const dest = `${ROOT}${id}/${safeName(asset.original_name)}`;
  db.runSync(
    `INSERT INTO transfers (id, kind, status, origin, name, mime, size, bytes_done, dest_uri, asset_id, created, updated)
     VALUES (?, 'download', 'queued', ?, ?, ?, ?, 0, ?, ?, ?, ?)`,
    [id, origin, asset.original_name, asset.mime, asset.size_bytes, dest, asset.id, now, now],
  );
  reload();
  pump();
  return id;
}

/** True if a backup upload for this photo-library id is already waiting or running. */
export function hasPendingBackup(deviceAssetIds: string[]): Set<string> {
  if (!deviceAssetIds.length) return new Set();
  const marks = deviceAssetIds.map(() => '?').join(',');
  const rows = db.getAllSync<{ device_asset_id: string }>(
    `SELECT device_asset_id FROM transfers WHERE kind = 'upload' AND status IN ('queued','running','paused','failed')
     AND device_asset_id IN (${marks})`,
    deviceAssetIds,
  );
  return new Set(rows.map((r) => r.device_asset_id));
}

// ---------- controls ----------

interface Control extends Cancellable {
  mode: 'pause' | 'cancel' | null;
}
const running = new Map<string, Control>();
let started = false;

/** Call once a session exists: interrupted transfers go back to the queue and resume. */
export function startTransfers() {
  if (!started) {
    started = true;
    db.runSync("UPDATE transfers SET status = 'queued' WHERE status = 'running'");
  }
  reload();
  pump();
}

export function stopTransfers() {
  started = false;
  for (const ctl of running.values()) {
    ctl.mode = 'pause';
    ctl.aborted = true;
    void ctl.cancel?.();
  }
}

export function retry(id: string) {
  const t = get(id);
  if (!t || t.status === 'running' || t.status === 'done') return;
  patch(id, { status: 'queued', error: null });
  pump();
}

export function retryAllFailed() {
  db.runSync("UPDATE transfers SET status = 'queued', error = NULL WHERE status IN ('failed','paused')");
  reload();
  pump();
}

async function interrupt(id: string, mode: 'pause' | 'cancel') {
  const ctl = running.get(id);
  if (!ctl) return false;
  ctl.mode = mode;
  ctl.aborted = true;
  await ctl.cancel?.();
  return true;
}

export async function pause(id: string) {
  if (!(await interrupt(id, 'pause'))) {
    const t = get(id);
    if (t?.status === 'queued') {
      patch(id, { status: 'paused' });
      settle(id, null, new Error('Paused'));
    }
  }
}

export async function cancel(id: string) {
  if (await interrupt(id, 'cancel')) return; // the runner finishes the cleanup
  const t = get(id);
  if (!t || t.status === 'done') return;
  await cleanupCanceled(t);
  patch(id, { status: 'canceled' });
  settle(id, null, new Error('Cancelled'));
}

async function cleanupCanceled(t: Transfer) {
  if (t.kind === 'upload') {
    if (t.tus_url) await tusTerminate(t.tus_url);
    if (t.owns_source && t.source_uri) await removeQuietly(dirOf(t.source_uri));
  } else if (t.dest_uri) {
    await removeQuietly(dirOf(t.dest_uri));
  }
}

/**
 * Forget finished and cancelled rows. Downloads the user asked for (Files → Download) stay
 * listed until removed one by one, since the row is how their file is found again; the
 * temporary copies made for Share / Save to Photos are deleted with their rows.
 */
export async function clearFinished() {
  const temp = db.getAllSync<Transfer>(
    "SELECT * FROM transfers WHERE kind = 'download' AND status = 'done' AND origin = 'viewer'",
  );
  for (const t of temp) if (t.dest_uri) await removeQuietly(dirOf(t.dest_uri));
  db.runSync(
    `DELETE FROM transfers WHERE status = 'canceled'
       OR (status = 'done' AND (kind = 'upload' OR origin = 'viewer'))`,
  );
  reload();
}

export async function remove(id: string) {
  const t = get(id);
  if (!t) return;
  if (t.status === 'running') await cancel(id);
  else if (t.status !== 'done') await cleanupCanceled(t);
  if (t.kind === 'download' && t.dest_uri) await removeQuietly(dirOf(t.dest_uri));
  db.runSync('DELETE FROM transfers WHERE id = ?', [id]);
  reload();
}

// ---------- runner ----------

function pump() {
  if (!started) return;
  const free = MAX_PARALLEL - running.size;
  if (free <= 0) return;
  const busy = [...running.keys()];
  const marks = busy.map(() => '?').join(',');
  const next = db.getAllSync<Transfer>(
    `SELECT * FROM transfers WHERE status = 'queued' ${busy.length ? `AND id NOT IN (${marks})` : ''}
     ORDER BY created ASC LIMIT ?`,
    [...busy, free],
  );
  for (const t of next) void run(t);
}

async function run(t: Transfer) {
  const ctl: Control = { mode: null, aborted: false };
  running.set(t.id, ctl);
  patch(t.id, { status: 'running', error: null });
  try {
    if (t.kind === 'upload') await runUpload(t, ctl);
    else await runDownload(t, ctl);
    const done = get(t.id);
    if (done) {
      for (const fn of doneListeners) fn(done);
      settle(t.id, done);
    }
  } catch (e) {
    if (ctl.mode === 'cancel') {
      await cleanupCanceled(get(t.id) ?? t);
      patch(t.id, { status: 'canceled' });
      settle(t.id, null, new Error('Cancelled'));
    } else if (ctl.mode === 'pause') {
      patch(t.id, { status: 'paused' });
      settle(t.id, null, new Error('Paused'));
    } else {
      const msg = e instanceof Error ? e.message : String(e);
      patch(t.id, { status: 'failed', error: msg });
      settle(t.id, null, new Error(msg));
    }
  } finally {
    running.delete(t.id);
    pump();
  }
}

/** Find the upload source; library assets are re-resolved if the old URI is gone. */
async function resolveSource(t: Transfer): Promise<{ uri: string; size: number }> {
  if (t.source_uri) {
    const size = await fileSize(t.source_uri);
    if (size !== null) return { uri: t.source_uri, size };
  }
  if (t.media_id) {
    const info = await MediaLibrary.getAssetInfoAsync(t.media_id, { shouldDownloadFromNetwork: true });
    if (info.localUri) {
      const size = await fileSize(info.localUri);
      if (size !== null) {
        patch(t.id, { source_uri: info.localUri, size });
        return { uri: info.localUri, size };
      }
    }
  }
  throw new Error('The file is no longer on this iPhone');
}

async function runUpload(t: Transfer, ctl: Control) {
  const session = await getSession();
  if (!session) throw new Error('Not logged in');
  const src = await resolveSource(t);
  if (src.size !== t.size) patch(t.id, { size: src.size });
  const deviceId = t.origin === 'backup' ? session.deviceId : null;

  let assetId: string | null = null;
  if (src.size > TUS_THRESHOLD) {
    assetId = await uploadTus(t, src, deviceId, ctl);
  } else {
    assetId = await uploadMultipart(t, src, deviceId, ctl);
  }

  if (t.device_asset_id && t.origin === 'backup') ledger.add(t.device_asset_id, assetId);
  if (t.owns_source && t.source_uri) await removeQuietly(dirOf(t.source_uri));
  patch(t.id, { status: 'done', bytes_done: src.size, asset_id: assetId, tus_url: null });
}

async function uploadMultipart(
  t: Transfer,
  src: { uri: string; size: number },
  deviceId: string | null,
  ctl: Control,
  retryAuth = true,
): Promise<string | null> {
  const s = await getSession();
  if (!s) throw new Error('Not logged in');
  const parameters: Record<string, string> = {};
  if (t.folder_id) parameters.folder_id = t.folder_id;
  if (deviceId && t.device_asset_id) {
    parameters.device_id = deviceId;
    parameters.device_asset_id = t.device_asset_id;
  }
  if (t.taken_at) parameters.created_at = t.taken_at;
  const task = FS.createUploadTask(
    `${s.serverUrl}/api/assets`,
    src.uri,
    {
      httpMethod: 'POST',
      uploadType: FS.FileSystemUploadType.MULTIPART,
      fieldName: 'file',
      mimeType: t.mime,
      parameters,
      headers: { Authorization: `Bearer ${s.accessToken}` },
      sessionType: FS.FileSystemSessionType.BACKGROUND,
    },
    (p) => progress(t.id, Math.min(src.size, p.totalBytesSent)),
  );
  ctl.cancel = () => task.cancelAsync();
  const res = await task.uploadAsync();
  ctl.cancel = undefined;
  if (!res || ctl.aborted) throw new AbortedError();
  if (res.status === 401 && retryAuth && (await refreshTokens())) {
    return uploadMultipart(t, src, deviceId, ctl, false);
  }
  if (res.status !== 201) throw new Error(`Upload failed (${res.status})`);
  try {
    return (JSON.parse(res.body) as { asset: { id: string } }).asset.id;
  } catch {
    return null;
  }
}

async function uploadTus(
  t: Transfer,
  src: { uri: string; size: number },
  deviceId: string | null,
  ctl: Control,
): Promise<string | null> {
  let url = get(t.id)?.tus_url ?? null;
  let offset = 0;
  if (url) {
    try {
      offset = await tusOffset(url);
    } catch (e) {
      if (!(e instanceof TusGoneError)) throw e;
      url = null;
    }
  }
  if (!url) {
    url = await tusCreate(src.size, {
      filename: t.name,
      filetype: t.mime,
      device_id: deviceId,
      device_asset_id: deviceId ? t.device_asset_id : null,
      created_at: t.taken_at,
      folder_id: t.folder_id,
    });
    offset = 0;
    patch(t.id, { tus_url: url, bytes_done: 0 });
  }

  const chunkDir = `${FS.cacheDirectory ?? ''}tus/`;
  await ensureDir(chunkDir);
  const chunkUri = `${chunkDir}${t.id}.part`;
  let conflicts = 0;
  try {
    while (offset < src.size) {
      if (ctl.aborted) throw new AbortedError();
      const length = Math.min(CHUNK_SIZE, src.size - offset);
      await writeChunk(src.uri, offset, length, chunkUri);
      if (ctl.aborted) throw new AbortedError();
      const base = offset;
      const r = await tusPatch(url, chunkUri, offset, (sent) => progress(t.id, base + Math.min(sent, length)), ctl);
      if (r.conflict) {
        // Our offset and the server's disagree (e.g. a PATCH landed but its reply was lost).
        if (++conflicts > 5) throw new Error('Upload offset keeps changing; try again later');
        offset = await tusOffset(url);
        continue;
      }
      conflicts = 0;
      offset = r.offset;
      patch(t.id, { bytes_done: offset });
      if (offset >= src.size) return r.assetId ?? null;
    }
    return null;
  } catch (e) {
    if (e instanceof TusGoneError) patch(t.id, { tus_url: null, bytes_done: 0 });
    throw e;
  } finally {
    await removeQuietly(chunkUri);
  }
}

async function runDownload(t: Transfer, ctl: Control, retryAuth = true): Promise<void> {
  if (!t.asset_id || !t.dest_uri) throw new Error('Broken download entry');
  await ensureDir(dirOf(t.dest_uri));
  const src = authedSource(`/api/assets/${t.asset_id}/original`);
  const fresh = get(t.id);
  const task = FS.createDownloadResumable(
    src.uri,
    t.dest_uri,
    { headers: src.headers, sessionType: FS.FileSystemSessionType.FOREGROUND },
    (p) => progress(t.id, p.totalBytesWritten),
    fresh?.resume_data ?? undefined,
  );
  ctl.cancel = async () => {
    if (ctl.mode === 'pause') {
      const saved = await task.pauseAsync();
      patch(t.id, { resume_data: saved.resumeData ?? null });
    } else {
      await task.cancelAsync();
    }
  };
  const res = fresh?.resume_data ? await task.resumeAsync() : await task.downloadAsync();
  ctl.cancel = undefined;
  if (!res || ctl.aborted) throw new AbortedError();
  if (res.status === 401 && retryAuth && (await refreshTokens())) {
    patch(t.id, { resume_data: null });
    return runDownload({ ...t, resume_data: null }, ctl, false);
  }
  if (res.status !== 200 && res.status !== 206) {
    await removeQuietly(t.dest_uri);
    patch(t.id, { resume_data: null });
    throw new Error(`Download failed (${res.status})`);
  }
  const size = (await fileSize(t.dest_uri)) ?? t.size;
  patch(t.id, { status: 'done', bytes_done: size, size, resume_data: null });
}

// ---------- derived ----------

export function summarize(items: Transfer[]) {
  const active = items.filter((t) => t.status === 'running' || t.status === 'queued');
  const total = active.reduce((n, t) => n + Math.max(t.size, 1), 0);
  const done = active.reduce((n, t) => n + Math.min(t.bytes_done, Math.max(t.size, 1)), 0);
  return {
    active: active.length,
    uploads: active.filter((t) => t.kind === 'upload').length,
    downloads: active.filter((t) => t.kind === 'download').length,
    failed: items.filter((t) => t.status === 'failed').length,
    ratio: total ? done / total : 0,
  };
}

export function useTransferSummary() {
  return summarize(useTransfers((s) => s.items));
}

export const TUS_LABEL = `Files over ${TUS_THRESHOLD / 1024 / 1024} MB upload in ${CHUNK_SIZE / 1024 / 1024} MB resumable chunks and continue where they stopped, even after the app is closed.`;
