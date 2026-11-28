import * as SQLite from 'expo-sqlite';

// Local record of what this phone has already backed up, plus small settings.
// Lets a backup pass skip known photos without asking the server about every one.
export const db = SQLite.openDatabaseSync('pivault.db');
db.execSync(`
  CREATE TABLE IF NOT EXISTS uploaded (
    local_id TEXT PRIMARY KEY NOT NULL,
    asset_id TEXT,
    uploaded_at INTEGER NOT NULL
  );
  CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY NOT NULL, value TEXT NOT NULL);
`);

export const ledger = {
  has(localIds: string[]): Set<string> {
    if (localIds.length === 0) return new Set();
    const marks = localIds.map(() => '?').join(',');
    const rows = db.getAllSync<{ local_id: string }>(
      `SELECT local_id FROM uploaded WHERE local_id IN (${marks})`,
      localIds,
    );
    return new Set(rows.map((r) => r.local_id));
  },
  add(localId: string, assetId: string | null) {
    db.runSync('INSERT OR REPLACE INTO uploaded (local_id, asset_id, uploaded_at) VALUES (?, ?, ?)', [
      localId,
      assetId,
      Date.now(),
    ]);
  },
  count(): number {
    return db.getFirstSync<{ n: number }>('SELECT COUNT(*) AS n FROM uploaded')?.n ?? 0;
  },
  clear() {
    db.runSync('DELETE FROM uploaded');
  },
};

export interface BackupSettings {
  /**
   * Automatic backup (on app open, on return to the foreground, in the background) runs only
   * once the user has seen the Backup tab and tapped "Start backup". Reset on logout.
   */
  backupEnabled: boolean;
  wifiOnly: boolean;
  /** Off by default: videos are large and the Pi starts out on an SD card. */
  includeVideos: boolean;
  background: boolean;
}

export const DEFAULT_BACKUP_SETTINGS: BackupSettings = {
  backupEnabled: false,
  wifiOnly: true,
  includeVideos: false,
  background: true,
};
const DEFAULTS = DEFAULT_BACKUP_SETTINGS;

export function getSettings(): BackupSettings {
  const row = db.getFirstSync<{ value: string }>("SELECT value FROM kv WHERE key = 'backup'");
  if (!row) return DEFAULTS;
  try {
    return { ...DEFAULTS, ...(JSON.parse(row.value) as Partial<BackupSettings>) };
  } catch {
    return DEFAULTS;
  }
}

export function setSettings(s: BackupSettings) {
  db.runSync("INSERT OR REPLACE INTO kv (key, value) VALUES ('backup', ?)", [JSON.stringify(s)]);
}

/** Small persisted key/value settings (JSON-encoded). */
export const kv = {
  get<T>(key: string, fallback: T): T {
    const row = db.getFirstSync<{ value: string }>('SELECT value FROM kv WHERE key = ?', [key]);
    if (!row) return fallback;
    try {
      return JSON.parse(row.value) as T;
    } catch {
      return fallback;
    }
  },
  set<T>(key: string, value: T) {
    db.runSync('INSERT OR REPLACE INTO kv (key, value) VALUES (?, ?)', [key, JSON.stringify(value)]);
  },
};
