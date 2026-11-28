// Tiny, dependency-free helpers for reading the access token's expiry. The token is never
// verified here (the server does that); we only need `exp` to refresh before it lapses.

const ALPHABET = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_';

/** base64url (or plain base64) → UTF-8 string. Returns null on malformed input. */
export function decodeBase64Url(input: string): string | null {
  const clean = input.replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
  if (clean.length % 4 === 1) return null;
  const bytes: number[] = [];
  let buffer = 0;
  let bits = 0;
  for (const ch of clean) {
    const v = ALPHABET.indexOf(ch);
    if (v < 0) return null;
    buffer = (buffer << 6) | v;
    bits += 6;
    if (bits >= 8) {
      bits -= 8;
      bytes.push((buffer >> bits) & 0xff);
    }
  }
  // Minimal UTF-8 decode (JWT payloads are JSON, nearly always ASCII).
  let out = '';
  for (let i = 0; i < bytes.length; i++) {
    const b = bytes[i];
    if (b < 0x80) out += String.fromCharCode(b);
    else if (b >= 0xc0 && b < 0xe0) out += String.fromCharCode(((b & 31) << 6) | (bytes[++i] & 63));
    else if (b >= 0xe0 && b < 0xf0)
      out += String.fromCharCode(((b & 15) << 12) | ((bytes[++i] & 63) << 6) | (bytes[++i] & 63));
    else {
      const cp = ((b & 7) << 18) | ((bytes[++i] & 63) << 12) | ((bytes[++i] & 63) << 6) | (bytes[++i] & 63);
      out += String.fromCodePoint(cp);
    }
  }
  return out;
}

/** The token's `exp` claim in milliseconds since the epoch, or null if it can't be read. */
export function jwtExpiryMs(token: string | null | undefined): number | null {
  if (!token) return null;
  const parts = token.split('.');
  if (parts.length !== 3) return null;
  const json = decodeBase64Url(parts[1]);
  if (!json) return null;
  try {
    const payload: unknown = JSON.parse(json);
    if (typeof payload !== 'object' || payload === null) return null;
    const exp = (payload as { exp?: unknown }).exp;
    return typeof exp === 'number' && Number.isFinite(exp) ? exp * 1000 : null;
  } catch {
    return null;
  }
}

/** Refresh this long before expiry. */
export const REFRESH_LEAD_MS = 60_000;

/**
 * Milliseconds until the token should be refreshed (0 = now). Null when the expiry is unknown,
 * in which case callers fall back to refreshing on a 401.
 */
export function msUntilRefresh(token: string | null | undefined, now: number, leadMs = REFRESH_LEAD_MS): number | null {
  const exp = jwtExpiryMs(token);
  if (exp === null) return null;
  return Math.max(0, exp - leadMs - now);
}
