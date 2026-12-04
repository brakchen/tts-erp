import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { readQuery, refreshRelative, writeQuery } from './query';

beforeEach(() => { vi.useFakeTimers(); vi.setSystemTime(new Date('2026-12-03T23:59:00Z')); window.history.replaceState(null, '', '/tts/v2/pages/intercept-stats'); });
afterEach(() => { vi.useRealTimers(); window.history.replaceState(null, '', '/'); });
describe('monitoring date intent in the URL', () => {
  it('keeps relative intent through URL normalization and resolves it again on reload', () => {
    const initial = readQuery(); expect(initial.relativeDays).toBe(7); expect(initial.filters.to).toBe('2026-12-03');
    writeQuery(initial, true); expect(window.location.search).toContain('range=7'); expect(window.location.search).not.toContain('from=');
    vi.setSystemTime(new Date('2026-12-04T00:01:00Z'));
    expect(readQuery().filters.to).toBe('2026-12-04'); expect(refreshRelative(initial).filters.from).toBe('2026-11-28');
  });
  it('leaves custom bounds and unbounded bookmarks fixed across UTC midnight', () => {
    for (const search of ['?from=2026-10-01&to=2026-10-23', '?allTime=true']) {
      window.history.replaceState(null, '', '/tts/v2/pages/intercept-stats' + search);
      const query = readQuery(); expect(query.relativeDays).toBeNull(); writeQuery(query, true);
      vi.setSystemTime(new Date('2026-12-04T00:01:00Z')); expect(refreshRelative(query)).toBe(query); expect(readQuery().filters).toEqual(query.filters);
    }
  });
});
