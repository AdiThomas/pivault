// Mirrors backend/app/schemas.py
export type AssetKind = 'photo' | 'video' | 'file';
export type AssetStatus = 'processing' | 'ready' | 'failed';

export interface Asset {
  id: string;
  kind: AssetKind;
  status: AssetStatus;
  original_name: string;
  mime: string;
  size_bytes: number;
  taken_at: string | null;
  sort_at: string;
  width: number | null;
  height: number | null;
  duration_s: number | null;
  lat: number | null;
  lon: number | null;
  folder_id: string | null;
  created_at: string;
}

export interface AssetPage {
  items: Asset[];
  next_cursor: string | null;
}

export interface Folder {
  id: string;
  name: string;
  parent_id: string | null;
  created_at: string;
}

export interface TokenPair {
  access_token: string;
  refresh_token: string;
  device_id: string | null;
}

export interface Stats {
  photos: number;
  videos: number;
  files: number;
  bytes_used: number;
  disk_total_bytes: number;
  disk_free_bytes: number;
}
