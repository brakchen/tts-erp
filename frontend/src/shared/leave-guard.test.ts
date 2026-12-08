import { renderHook } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { hasPendingLeave, useLeaveGuard } from './leave-guard';

describe('shared leave guard', () => {
  it('reports a pending leave while a mounted guard protects', () => {
    expect(hasPendingLeave()).toBe(false);
    const { unmount } = renderHook(() => useLeaveGuard(true));
    expect(hasPendingLeave()).toBe(true);
    unmount();
    expect(hasPendingLeave()).toBe(false);
  });

  it('drops the pending leave when the guard stops protecting', () => {
    const { rerender, unmount } = renderHook(
      ({ protect }: { protect: boolean }) => useLeaveGuard(protect),
      { initialProps: { protect: true } },
    );
    expect(hasPendingLeave()).toBe(true);
    rerender({ protect: false });
    expect(hasPendingLeave()).toBe(false);
    unmount();
    expect(hasPendingLeave()).toBe(false);
  });

  it('keeps the pending leave while any mounted guard still protects', () => {
    const first = renderHook(({ protect }: { protect: boolean }) => useLeaveGuard(protect), { initialProps: { protect: true } });
    const second = renderHook(({ protect }: { protect: boolean }) => useLeaveGuard(protect), { initialProps: { protect: false } });
    // One protecting guard is enough for the whole page.
    expect(hasPendingLeave()).toBe(true);
    first.rerender({ protect: false });
    expect(hasPendingLeave()).toBe(false);
    second.rerender({ protect: true });
    expect(hasPendingLeave()).toBe(true);
    first.unmount();
    expect(hasPendingLeave()).toBe(true);
    second.unmount();
    expect(hasPendingLeave()).toBe(false);
  });
});
