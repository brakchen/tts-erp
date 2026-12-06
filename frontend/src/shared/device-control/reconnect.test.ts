import { describe, expect, it } from 'vitest';
import { RECONNECT_MAX_ATTEMPTS, reconnectDelay, sessionReconnectable } from './reconnect';

describe('reconnect policy', () => {
  it('backs off exponentially and caps at ten seconds', () => {
    expect([0, 1, 2, 3, 4, 5].map(reconnectDelay)).toEqual([1000, 2000, 4000, 8000, 10000, 10000]);
    expect(reconnectDelay(-1)).toBe(1000);
    expect(reconnectDelay(1.9)).toBe(2000);
    expect(RECONNECT_MAX_ATTEMPTS).toBeGreaterThan(0);
  });

  it('only reconnects while the token has more than five seconds left', () => {
    const now = Date.parse('2026-12-06T12:00:00Z');
    expect(sessionReconnectable('2026-12-06T12:00:06Z', now)).toBe(true);
    expect(sessionReconnectable('2026-12-06T12:00:04Z', now)).toBe(false);
    expect(sessionReconnectable('2026-12-06T11:59:59Z', now)).toBe(false);
    expect(sessionReconnectable('not-a-date', now)).toBe(false);
  });
});
