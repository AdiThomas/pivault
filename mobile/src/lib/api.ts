import { getSession, useAuth } from './auth';
import type { Asset, AssetPage, Folder, Stats, TokenPair } from './types';

export class ApiError extends Error {
  constructor(
    public status: number,
    message: string,
  ) {
    super(message);
  }
}

export function normalizeServerUrl(url: string): string {
  const trimmed = url.trim().replace(/\/+$/, '');
  return /^https?:\/\//.test(trimmed) ? trimmed : `https://${trimmed}`;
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
  const res = await fetch(`${s.serverUrl}${path}`, {
    ...init,
    headers: {
      ...(init.body ? { 'Content-Type': 'application/json' } : {}),
      ...init.headers,
      Authorization: `Bearer ${s.accessToken}`,
    },
  });
  if (res.status === 401 && retry && (await refreshTokens())) {
    return request<T>(path, init, false);
  }
  if (!res.ok) throw new ApiError(res.status, await errorText(res));
  return (res.status === 204 ? undefined : await res.json()) as T;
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
  folderAssets: (folderId: string | null) =>
    request<AssetPage>(
      folderId ? `/api/assets?folder_id=${folderId}&limit=200` : '/api/assets?kind=file&root_only=true&limit=200',
    ),
  folders: (parentId: string | null) =>
    request<Folder[]>(`/api/folders${parentId ? `?parent_id=${parentId}` : ''}`),
  createFolder: (name: string, parentId: string | null) =>
    request<Folder>('/api/folders', {
      method: 'POST',
      body: JSON.stringify({ name, parent_id: parentId }),
    }),
  deleteAsset: (id: string) => request<void>(`/api/assets/${id}`, { method: 'DELETE' }),
  check: (deviceId: string, ids: string[]) =>
    request<{ missing: string[] }>('/api/assets/check', {
      method: 'POST',
      body: JSON.stringify({ device_id: deviceId, device_asset_ids: ids }),
    }),
  thumb: (a: Asset, size: 'thumb' | 'preview' = 'thumb') =>
    authedSource(`/api/assets/${a.id}/thumbnail?size=${size}`),
  original: (a: Asset) => authedSource(`/api/assets/${a.id}/original`),
};
