// Minimal tus 1.0.0 client (core + creation) for the PiVault API at /api/uploads.
//
// Chunks are read straight from the source file with expo-file-system's FileHandle
// (SDK 54+ `File.open()` / `readBytes`), written to a small temp file, and sent with the
// legacy native uploader as a binary PATCH. That keeps 8 MB of bytes out of JS base64 and
// gives per-chunk progress plus cancellation. If FileHandle is unavailable, we fall back to
// legacy `readAsStringAsync({ position, length, encoding: base64 })`, which is native too.
import { File, FileMode } from 'expo-file-system';
import * as FS from 'expo-file-system/legacy';

import { refreshTokens } from './api';
import { getSession } from './auth';

export const TUS_THRESHOLD = 50 * 1024 * 1024;
export const CHUNK_SIZE = 8 * 1024 * 1024;
const TUS = { 'Tus-Resumable': '1.0.0' };

export class TusGoneError extends Error {}
export class AbortedError extends Error {
  constructor() {
    super('aborted');
  }
}

export interface TusMeta {
  filename: string;
  filetype: string;
  device_id?: string | null;
  device_asset_id?: string | null;
  created_at?: string | null;
  folder_id?: string | null;
}

const B64 = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/';

function utf8(s: string): number[] {
  const out: number[] = [];
  for (const ch of s) {
    let c = ch.codePointAt(0) ?? 0;
    if (c < 0x80) out.push(c);
    else if (c < 0x800) out.push(0xc0 | (c >> 6), 0x80 | (c & 63));
    else if (c < 0x10000) out.push(0xe0 | (c >> 12), 0x80 | ((c >> 6) & 63), 0x80 | (c & 63));
    else {
      c = Math.min(c, 0x10ffff);
      out.push(0xf0 | (c >> 18), 0x80 | ((c >> 12) & 63), 0x80 | ((c >> 6) & 63), 0x80 | (c & 63));
    }
  }
  return out;
}

/** UTF-8 → base64 without relying on btoa/TextEncoder (filenames can be non-ASCII). */
export function base64Utf8(s: string): string {
  const b = utf8(s);
  let out = '';
  for (let i = 0; i < b.length; i += 3) {
    const n = (b[i] << 16) | ((b[i + 1] ?? 0) << 8) | (b[i + 2] ?? 0);
    out += B64[(n >> 18) & 63] + B64[(n >> 12) & 63];
    out += i + 1 < b.length ? B64[(n >> 6) & 63] : '=';
    out += i + 2 < b.length ? B64[n & 63] : '=';
  }
  return out;
}

export function encodeMetadata(meta: TusMeta): string {
  return Object.entries(meta)
    .filter(([, v]) => typeof v === 'string' && v.length > 0)
    .map(([k, v]) => `${k} ${base64Utf8(v as string)}`)
    .join(',');
}

function header(headers: Record<string, string> | undefined, name: string): string | undefined {
  if (!headers) return undefined;
  const key = Object.keys(headers).find((k) => k.toLowerCase() === name.toLowerCase());
  return key ? headers[key] : undefined;
}

async function authed(): Promise<{ base: string; auth: Record<string, string> }> {
  const s = await getSession();
  if (!s) throw new Error('Not logged in');
  return { base: s.serverUrl, auth: { Authorization: `Bearer ${s.accessToken}` } };
}

/** POST /api/uploads → absolute upload URL. */
export async function tusCreate(size: number, meta: TusMeta, retry = true): Promise<string> {
  const { base, auth } = await authed();
  const res = await fetch(`${base}/api/uploads`, {
    method: 'POST',
    headers: { ...TUS, ...auth, 'Upload-Length': String(size), 'Upload-Metadata': encodeMetadata(meta) },
  });
  if (res.status === 401 && retry && (await refreshTokens())) return tusCreate(size, meta, false);
  if (res.status !== 201) throw new Error(`Could not start upload (${res.status})`);
  const loc = res.headers.get('Location');
  if (!loc) throw new Error('Server did not return an upload location');
  return /^https?:\/\//.test(loc) ? loc : `${base}${loc.startsWith('/') ? '' : '/'}${loc}`;
}

/** HEAD → server's current offset, or throws TusGoneError if the upload no longer exists. */
export async function tusOffset(url: string, retry = true): Promise<number> {
  const { auth } = await authed();
  const res = await fetch(url, { method: 'HEAD', headers: { ...TUS, ...auth, 'Cache-Control': 'no-store' } });
  if (res.status === 401 && retry && (await refreshTokens())) return tusOffset(url, false);
  if (res.status === 404 || res.status === 410) throw new TusGoneError('Upload expired on the server');
  if (!res.ok) throw new Error(`Upload status check failed (${res.status})`);
  const off = Number(res.headers.get('Upload-Offset'));
  if (!Number.isFinite(off)) throw new Error('Server sent no Upload-Offset');
  return off;
}

export async function tusTerminate(url: string): Promise<void> {
  try {
    const { auth } = await authed();
    await fetch(url, { method: 'DELETE', headers: { ...TUS, ...auth } });
  } catch {
    // Best effort: the server cleans up idle uploads on its own.
  }
}

/** Copy bytes [offset, offset+length) of `srcUri` into a fresh file at `destUri`. */
export async function writeChunk(srcUri: string, offset: number, length: number, destUri: string): Promise<void> {
  try {
    const src = new File(srcUri);
    const handle = src.open(FileMode.ReadOnly);
    let bytes: Uint8Array;
    try {
      handle.offset = offset;
      bytes = await handle.readBytes(length);
    } finally {
      handle.close();
    }
    if (bytes.length !== length) throw new Error(`short read (${bytes.length}/${length})`);
    const dest = new File(destUri);
    if (dest.exists) dest.delete();
    dest.create();
    await dest.write(bytes);
  } catch (e) {
    if (e instanceof Error && e.message.startsWith('short read')) throw e;
    // Fallback: legacy API, native base64 read → native base64 write (no JS decoding).
    const b64 = await FS.readAsStringAsync(srcUri, { encoding: FS.EncodingType.Base64, position: offset, length });
    await FS.writeAsStringAsync(destUri, b64, { encoding: FS.EncodingType.Base64 });
  }
}

export interface ChunkResult {
  offset: number;
  conflict?: boolean;
  assetId?: string;
  duplicate?: boolean;
}

export interface Cancellable {
  cancel?: () => Promise<void>;
  aborted: boolean;
}

/** PATCH one chunk. Reports bytes sent within this chunk through onProgress. */
export async function tusPatch(
  url: string,
  chunkUri: string,
  offset: number,
  onProgress: (sent: number) => void,
  ctl: Cancellable,
  retry = true,
): Promise<ChunkResult> {
  const { auth } = await authed();
  const task = FS.createUploadTask(
    url,
    chunkUri,
    {
      httpMethod: 'PATCH',
      uploadType: FS.FileSystemUploadType.BINARY_CONTENT,
      mimeType: 'application/offset+octet-stream',
      headers: {
        ...TUS,
        ...auth,
        'Content-Type': 'application/offset+octet-stream',
        'Upload-Offset': String(offset),
      },
      sessionType: FS.FileSystemSessionType.FOREGROUND,
    },
    (p) => onProgress(p.totalBytesSent),
  );
  ctl.cancel = () => task.cancelAsync();
  const res = await task.uploadAsync();
  ctl.cancel = undefined;
  if (!res || ctl.aborted) throw new AbortedError();
  if (res.status === 401 && retry && (await refreshTokens())) {
    return tusPatch(url, chunkUri, offset, onProgress, ctl, false);
  }
  if (res.status === 409 || res.status === 423) return { offset, conflict: true };
  if (res.status === 404 || res.status === 410) throw new TusGoneError('Upload expired on the server');
  if (res.status !== 204 && res.status !== 200) throw new Error(`Chunk upload failed (${res.status})`);
  const next = Number(header(res.headers, 'Upload-Offset'));
  return {
    offset: Number.isFinite(next) ? next : offset,
    assetId: header(res.headers, 'Upload-Asset-Id'),
    duplicate: header(res.headers, 'Upload-Duplicate') === 'true',
  };
}
