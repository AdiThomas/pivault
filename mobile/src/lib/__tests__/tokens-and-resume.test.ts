/// <reference types="jest" />
/// <reference types="node" />
import { decodeBase64Url, jwtExpiryMs, msUntilRefresh, REFRESH_LEAD_MS } from '../jwt';
import { decideTusResume, MAX_TUS_RESTARTS } from '../tusResume';

function b64url(s: string): string {
  return Buffer.from(s, 'utf8').toString('base64').replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
}
function token(payload: object): string {
  return `${b64url(JSON.stringify({ alg: 'HS256', typ: 'JWT' }))}.${b64url(JSON.stringify(payload))}.sig`;
}

describe('JWT expiry parsing', () => {
  it('decodes base64url, with and without padding, including UTF-8', () => {
    for (const s of ['a', 'ab', 'abc', '{"sub":"x?>"}', 'Été 🌊']) {
      expect(decodeBase64Url(b64url(s))).toBe(s);
      expect(decodeBase64Url(Buffer.from(s).toString('base64'))).toBe(s);
    }
  });
  it('rejects malformed base64', () => {
    expect(decodeBase64Url('a')).toBeNull();
    expect(decodeBase64Url('ab$c')).toBeNull();
  });
  it('reads exp in milliseconds', () => {
    expect(jwtExpiryMs(token({ sub: 'u', exp: 1_800_000_000 }))).toBe(1_800_000_000_000);
  });
  it('returns null for missing or bad tokens', () => {
    expect(jwtExpiryMs(null)).toBeNull();
    expect(jwtExpiryMs('not-a-jwt')).toBeNull();
    expect(jwtExpiryMs('a.b.c')).toBeNull();
    expect(jwtExpiryMs(token({ sub: 'u' }))).toBeNull();
    expect(jwtExpiryMs(token({ exp: '123' }))).toBeNull();
    expect(jwtExpiryMs(`x.${b64url('[1,2]')}.y`)).toBeNull();
  });
  it('schedules the refresh 60 s before expiry, never negative', () => {
    const now = 1_000_000_000_000;
    const t = token({ exp: (now + 15 * 60_000) / 1000 });
    expect(msUntilRefresh(t, now)).toBe(15 * 60_000 - REFRESH_LEAD_MS);
    expect(msUntilRefresh(t, now + 14.5 * 60_000)).toBe(0);
    expect(msUntilRefresh(t, now + 20 * 60_000)).toBe(0);
    expect(msUntilRefresh('garbage', now)).toBeNull();
  });
});

describe('decideTusResume', () => {
  const size = 100;
  const status = (offset: number, assetId: string | null = null, length: number | null = size) =>
    ({ kind: 'status', offset, length, assetId }) as const;

  it('finished with an asset id → done with that id', () => {
    expect(decideTusResume(status(100, 'asset-1'), size, 0)).toEqual({ action: 'done', assetId: 'asset-1' });
  });
  it('all bytes there but no asset id → finalize (never done without an id)', () => {
    expect(decideTusResume(status(100), size, 0)).toEqual({ action: 'finalize' });
  });
  it('partial → continue from the server offset', () => {
    expect(decideTusResume(status(40), size, 0)).toEqual({ action: 'continue', offset: 40 });
    expect(decideTusResume(status(0, null, null), size, 0)).toEqual({ action: 'continue', offset: 0 });
  });
  it('404/410 → restart once, then fail with a reason', () => {
    expect(decideTusResume({ kind: 'gone' }, size, 0)).toEqual({ action: 'restart' });
    const d = decideTusResume({ kind: 'gone' }, size, MAX_TUS_RESTARTS);
    expect(d.action).toBe('fail');
    expect(d.action === 'fail' && d.reason).toMatch(/Retry/);
  });
  it('length mismatch or impossible offset → restart once, then fail', () => {
    expect(decideTusResume(status(10, null, 999), size, 0)).toEqual({ action: 'restart' });
    expect(decideTusResume(status(150), size, 0)).toEqual({ action: 'restart' });
    expect(decideTusResume(status(150), size, 1).action).toBe('fail');
  });
});
