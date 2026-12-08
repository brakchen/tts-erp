import { useEffect } from 'react';

/**
 * Shared registry of the mounted unsaved-changes guards.
 *
 * The native beforeunload prompt only covers full document unloads, so a
 * client-side route change needs its own signal: how many mounted guards
 * currently protect their page.
 */
let activeGuards = 0;

/** Keeps the native leave prompt while `protect` is true. */
export function useLeaveGuard(protect: boolean): void {
  useEffect(() => {
    if (!protect) return;
    const guard = (event: BeforeUnloadEvent) => { event.preventDefault(); event.returnValue = ''; };
    window.addEventListener('beforeunload', guard);
    activeGuards += 1;
    return () => {
      window.removeEventListener('beforeunload', guard);
      activeGuards -= 1;
    };
  }, [protect]);
}

/** True while any mounted guard protects unsaved work. */
export function hasPendingLeave(): boolean {
  return activeGuards > 0;
}
