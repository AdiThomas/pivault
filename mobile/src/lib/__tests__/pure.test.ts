/// <reference types="jest" />
/// <reference types="node" />
// SQLite is native: give the modules that open it at import time a no-op database.
jest.mock('expo-sqlite', () => ({
  openDatabaseSync: () => ({
    execSync: () => undefined,
    runSync: () => undefined,
    getAllSync: () => [],
    getFirstSync: () => null,
  }),
}));

import { normalizeServerUrl } from '../api';
import { summarize, type Transfer } from '../transfers';
import { base64Utf8, encodeMetadata } from '../tus';

describe('normalizeServerUrl', () => {
  it('defaults tailnet names to https', () => {
    expect(normalizeServerUrl('pivault.tail1234.ts.net/')).toBe('https://pivault.tail1234.ts.net');
  });
  it('defaults LAN IPs and explicit ports to http', () => {
    expect(normalizeServerUrl('192.168.1.20:8000')).toBe('http://192.168.1.20:8000');
    expect(normalizeServerUrl('mypc.local:8000')).toBe('http://mypc.local:8000');
  });
  it('keeps an explicit scheme', () => {
    expect(normalizeServerUrl(' http://10.0.0.5:8000/ ')).toBe('http://10.0.0.5:8000');
  });
});

describe('tus metadata', () => {
  it('base64-encodes UTF-8 like the server decodes it', () => {
    expect(base64Utf8('IMG_0001.MOV')).toBe(Buffer.from('IMG_0001.MOV').toString('base64'));
    expect(base64Utf8('Été 🌊.mov')).toBe(Buffer.from('Été 🌊.mov', 'utf8').toString('base64'));
  });
  it('skips empty values', () => {
    expect(encodeMetadata({ filename: 'a.mp4', filetype: 'video/mp4', folder_id: null, device_id: '' })).toBe(
      `filename ${Buffer.from('a.mp4').toString('base64')},filetype ${Buffer.from('video/mp4').toString('base64')}`,
    );
  });
});

describe('summarize', () => {
  const base = { bytes_done: 0, size: 100, kind: 'upload', status: 'queued' } as Transfer;
  it('computes overall progress over active transfers only', () => {
    const s = summarize([
      { ...base, id: 'a', status: 'running', bytes_done: 50 },
      { ...base, id: 'b', status: 'queued' },
      { ...base, id: 'c', status: 'done', bytes_done: 100 },
      { ...base, id: 'd', status: 'failed' },
    ]);
    expect(s.active).toBe(2);
    expect(s.failed).toBe(1);
    expect(s.ratio).toBeCloseTo(0.25);
  });
});
