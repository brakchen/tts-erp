/** Reconnect policy for the device-control WebSocket pipeline. */

export const RECONNECT_MAX_ATTEMPTS = 5;
const RECONNECT_BASE_MS = 1_000;
const RECONNECT_MAX_MS = 10_000;
const EXPIRY_MARGIN_MS = 5_000;

/** Exponential backoff: 1s, 2s, 4s, 8s, 10s. */
export function reconnectDelay(attempt: number): number {
  const exponent = Math.max(0, Math.trunc(attempt));
  return Math.min(RECONNECT_BASE_MS * 2 ** exponent, RECONNECT_MAX_MS);
}

/** A token can only open a new WebSocket while it is still valid. */
export function sessionReconnectable(expiresAt: string, now = Date.now()): boolean {
  const expiry = Date.parse(expiresAt);
  return Number.isFinite(expiry) && expiry - now > EXPIRY_MARGIN_MS;
}
