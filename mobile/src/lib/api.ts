import { getSession, useAuth } from './auth';
import type {
  Asset,
  AssetPage,
  AssetWithTrash,
  BulkAction,
  BulkOut,
  Folder,
  FolderDetail,
  PiAction,
  PiActionResult,
  PiContainer,
  PiLogs,
  PiStatus,
  SearchParams,
  Stats,
  TokenPair,
  YearGroup,
} from './types';

export class ApiError extends Error {
  constructor(
    public status: number,
    message: string,
  ) {
    super(message);
  }
}

/**
 * Accepts the tailnet name (`pivault.tail1234.ts.net` → https) or a dev URL such as
 * `192.168.1.20:8000` / `http://192.168.1.20:8000`. A bare IP or an explicit port means a
 * plain-HTTP dev server on the LAN, so those default to http:// instead of https://.
 */
export function normalizeServerUrl(url: string): string {
  const trimmed = url.trim().replace(/\/+$/, '');
  if (/^https?:\/\//i.test(trimmed)) return trimmed;
  const host = trimmed.split('/')[0];
  const isIp = /^\d{1,3}(\.\d{1,3}){3}(:\d+)?$/.test(host);
  const hasPort = /:\d+$/.test(host);
  const isLocal = /^localhost(:\d+)?$/i.test(host) || /\.local(:\d+)?$/i.test(host);
  return `${isIp || hasPort || isLocal ? 'http' : 'https'}://${trimmed}`;
}

export function errorMessage(e: unknown): string {
  if (e instanceof ApiError && e.status === 0) return 'Can\'t reach your PiVault. Is Tailscale on?';
  if (e instanceof Error) return e.message;
  return String(e);
}

export async function login(
  serverUrl: string,
  email: string,
  password: string,
  deviceName: string,
): Promise<void> {
  const base = normalizeServerUrl(serverUrl);
  const res = await fetch(`${base}/api/auth/login`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ email, password, device_name: deviceName }),
  });
  if (!res.ok) throw new ApiError(res.status, await errorText(res));
  const t = (await res.json()) as TokenPair;
  await useAuth.getState().save({
    serverUrl: base,
    accessToken: t.access_token,
    refreshToken: t.refresh_token,
    deviceId: t.device_id,
  });
}

let refreshing: Promise<boolean> | null = null;

/** Swap the refresh token for a new pair. Concurrent callers share one request. */
export function refreshTokens(): Promise<boolean> {
  refreshing ??= (async () => {
    const s = await getSession();
    if (!s) return false;
    const res = await fetch(`${s.serverUrl}/api/auth/refresh`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ refresh_token: s.refreshToken }),
    });
    if (!res.ok) {
      await useAuth.getState().clear(); // refresh token dead: back to login
      return false;
    }
    const t = (await res.json()) as TokenPair;
    await useAuth.getState().save({ ...s, accessToken: t.access_token, refreshToken: t.refresh_token });
    return true;
  })().finally(() => {
    refreshing = null;
  });
  return refreshing;
}

async function errorText(res: Response): Promise<string> {
  try {
    const body = await res.json();
    return typeof body.detail === 'string' ? body.detail : JSON.stringify(body.detail);
  } catch {
    return `HTTP ${res.status}`;
  }
}

export async function request<T>(path: string, init: RequestInit = {}, retry = true): Promise<T> {
  const s = await getSession();
  if (!s) throw new ApiError(401, 'Not logged in');
  let res: Response;
  try {
    res = await fetch(`${s.serverUrl}${path}`, {
      ...init,
      headers: {
        ...(init.body ? { 'Content-Type': 'application/json' } : {}),
        ...init.headers,
        Authorization: `Bearer ${s.accessToken}`,
      },
    });
  } catch (e) {
    // fetch only rejects on network failure (offline, Tailscale off, DNS).
    throw new ApiError(0, e instanceof Error ? e.message : 'Network request failed');
  }
  if (res.status === 401 && retry && (await refreshTokens())) {
    return request<T>(path, init, false);
  }
  if (!res.ok) throw new ApiError(res.status, await errorText(res));
  if (res.status === 204) return undefined as T;
  const text = await res.text();
  return (text ? JSON.parse(text) : undefined) as T;
}

/** Current auth header, for native transfers that do their own HTTP. */
export async function authHeader(): Promise<Record<string, string>> {
  const s = await getSession();
  return s ? { Authorization: `Bearer ${s.accessToken}` } : {};
}

/** Revoke the refresh token on the server (best effort), then forget the session locally. */
export async function logout(): Promise<void> {
  const s = await getSession();
  if (s) {
    try {
      await fetch(`${s.serverUrl}/api/auth/logout`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ refresh_token: s.refreshToken }),
      });
    } catch {
      // Offline: the token still expires on its own.
    }
  }
  await useAuth.getState().clear();
}

function qs(params: Record<string, string | number | null | undefined>): string {
  const parts = Object.entries(params)
    .filter(([, v]) => v !== undefined && v !== null && v !== '')
    .map(([k, v]) => `${k}=${encodeURIComponent(String(v))}`);
  return parts.length ? `?${parts.join('&')}` : '';
}

/** URL + headers for expo-image / expo-video, which fetch on their own. */
export function authedSource(path: string) {
  const s = useAuth.getState().session;
  return {
    uri: `${s?.serverUrl ?? ''}${path}`,
    headers: { Authorization: `Bearer ${s?.accessToken ?? ''}` },
  };
}

export const api = {
  me: () => request<{ id: string; email: string }>('/api/me'),
  stats: () => request<Stats>('/api/stats'),
  timeline: (cursor?: string | null) =>
    request<AssetPage>(`/api/assets?limit=120${cursor ? `&cursor=${encodeURIComponent(cursor)}` : ''}`),
  folderAssets: (folderId: string | null, cursor?: string | null) =>
    request<AssetPage>(
      `/api/assets${folderId ? qs({ folder_id: folderId, limit: 200, cursor }) : qs({ kind: 'file', root_only: 'true', limit: 200, cursor })}`,
    ),
  folders: (parentId: string | null) =>
    request<Folder[]>(`/api/folders${parentId ? `?parent_id=${parentId}` : ''}`),
  createFolder: (name: string, parentId: string | null) =>
    request<Folder>('/api/folders', {
      method: 'POST',
      body: JSON.stringify({ name, parent_id: parentId }),
    }),
  folder: (id: string) => request<FolderDetail>(`/api/folders/${id}`),
  renameFolder: (id: string, name: string) =>
    request<Folder>(`/api/folders/${id}`, { method: 'PATCH', body: JSON.stringify({ name }) }),
  moveFolder: (id: string, parentId: string | null) =>
    request<Folder>(`/api/folders/${id}`, { method: 'PATCH', body: JSON.stringify({ parent_id: parentId }) }),
  deleteFolder: (id: string) => request<void>(`/api/folders/${id}`, { method: 'DELETE' }),
  asset: (id: string) => request<AssetWithTrash>(`/api/assets/${id}`),
  deleteAsset: (id: string, permanent = false) =>
    request<void>(`/api/assets/${id}${permanent ? '?permanent=true' : ''}`, { method: 'DELETE' }),
  restoreAsset: (id: string) => request<Asset>(`/api/assets/${id}/restore`, { method: 'POST' }),
  renameAsset: (id: string, name: string) =>
    request<Asset>(`/api/assets/${id}`, { method: 'PATCH', body: JSON.stringify({ original_name: name }) }),
  moveAsset: (id: string, folderId: string | null) =>
    request<Asset>(`/api/assets/${id}`, { method: 'PATCH', body: JSON.stringify({ folder_id: folderId }) }),
  bulk: (action: BulkAction, ids: string[], folderId?: string | null) =>
    request<BulkOut>('/api/assets/bulk', {
      method: 'POST',
      body: JSON.stringify(action === 'move' ? { action, ids, folder_id: folderId ?? null } : { action, ids }),
    }),
  trash: (cursor?: string | null) => request<AssetPage>(`/api/trash${qs({ limit: 120, cursor })}`),
  search: (p: SearchParams) =>
    request<AssetPage>(`/api/search${qs({ q: p.q?.trim(), from: p.from, to: p.to, kind: p.kind, cursor: p.cursor, limit: 120 })}`),
  onThisDay: () => request<YearGroup[]>('/api/assets/on-this-day'),
  pi: {
    status: () => request<PiStatus>('/api/pi/status'),
    containers: () => request<PiContainer[]>('/api/pi/containers'),
    logs: (name: string, lines = 200) => request<PiLogs>(`/api/pi/logs/${encodeURIComponent(name)}${qs({ lines })}`),
    confirm: (password: string) =>
      request<{ confirm_token: string; expires_in: number }>('/api/pi/confirm', {
        method: 'POST',
        body: JSON.stringify({ password }),
      }),
    action: (action: PiAction, body: { target?: string; confirm_token?: string } = {}) =>
      request<PiActionResult>(`/api/pi/actions/${action}`, { method: 'POST', body: JSON.stringify(body) }),
  },
  check: (deviceId: string, ids: string[]) =>
    request<{ missing: string[] }>('/api/assets/check', {
      method: 'POST',
      body: JSON.stringify({ device_id: deviceId, device_asset_ids: ids }),
    }),
  thumb: (a: Asset, size: 'thumb' | 'preview' = 'thumb') =>
    authedSource(`/api/assets/${a.id}/thumbnail?size=${size}`),
  original: (a: Asset) => authedSource(`/api/assets/${a.id}/original`),
};
