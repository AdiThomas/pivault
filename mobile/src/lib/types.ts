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
  /** True when free space is under min_free_bytes; uploads are refused with 507. */
  low_space?: boolean;
  min_free_bytes?: number;
}

export interface AssetWithTrash extends Asset {
  deleted_at?: string | null;
}

export interface BulkOut {
  ok: number;
  failed: { id: string; reason: string }[];
}

export type BulkAction = 'delete' | 'restore' | 'move' | 'purge';

export interface YearGroup {
  year: number;
  items: Asset[];
}

export interface Crumb {
  id: string;
  name: string;
}

export interface FolderDetail extends Folder {
  path: Crumb[];
}

export interface SearchParams {
  q?: string;
  from?: string;
  to?: string;
  kind?: AssetKind;
  cursor?: string | null;
}

// ---- Pi control: the API passes pi-agent's shapes through (pi-agent/pivault_agent/status.py) ----

export type RunStatus = 'ok' | 'failed' | 'running' | null;

export interface PiDisk {
  mount: string;
  device: string;
  fstype: string;
  total_bytes: number;
  used_bytes: number;
}

export interface PiSmart {
  device: string;
  model: string | null;
  health: 'PASSED' | 'FAILED' | 'unknown';
  temp_c: number | null;
  power_on_hours: number | null;
  percent_used: number | null;
}

export interface PiStatus {
  cpu_percent: number;
  load_avg: number[];
  mem_total_bytes: number;
  mem_used_bytes: number;
  temp_c: number | null;
  uptime_s: number;
  throttled: { under_voltage: boolean; throttled: boolean; raw: string } | null;
  disks: PiDisk[];
  smart: PiSmart[];
  snapraid: { last_sync_at: string | null; last_status: RunStatus };
  backup: { last_run_at: string | null; last_status: RunStatus };
  tailscale: { online: boolean; hostname: string | null; ip: string | null };
  job?: { running: string | null; started_at: string | null };
}

export interface PiContainer {
  name: string;
  state: string;
  status?: string; // pi-agent: "Up 3 days (healthy)"
  image?: string;
  since?: string; // PLAN.md wording; tolerated if the API renames it
}

export interface PiLogs {
  name?: string;
  lines: string[];
}

export type PiAction = 'restart_container' | 'run_backup' | 'snapraid_sync' | 'reboot' | 'shutdown';

export interface PiActionResult {
  accepted: boolean;
  detail?: string;
  audit_id?: string | number | null;
}
