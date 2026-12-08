import { useEffect, useRef } from 'react';
import { toast } from '@heroui/react';
import { pushPageEntry } from '../../app/router';

const positionKey = 'runtimeConfigPosition';
const selectedKey = () => new URLSearchParams(window.location.search).get('configKey');
const position = () => Number.isSafeInteger(window.history.state?.[positionKey]) ? window.history.state[positionKey] as number : 0;

/** URL selection only; the existing workflow still owns edits and leave decisions. */
export function useConfigLocation(options: {
  dirty: boolean; busy: boolean; protect: (action: () => void) => void; navigate: (key: string | null) => void;
}) {
  const latest = useRef(options); latest.current = options;
  const current = useRef(position());
  const restore = useRef<{ delta: number; ask: boolean } | undefined>(undefined);
  const allowed = useRef(false);
  useEffect(() => {
    window.history.replaceState({ ...window.history.state, [positionKey]: current.current }, '', window.location.href);
    function popped() {
      if (restore.current) {
        const pending = restore.current; restore.current = undefined;
        if (pending.ask) latest.current.protect(() => { allowed.current = true; window.history.go(pending.delta); });
        return;
      }
      const next = position();
      const delta = next - current.current;
      if (!allowed.current && delta && (latest.current.dirty || latest.current.busy)) {
        restore.current = { delta, ask: !latest.current.busy };
        window.history.go(-delta);
        if (latest.current.busy) toast.warning('操作进行中，请完成后再切换配置');
        return;
      }
      allowed.current = false; current.current = next;
      latest.current.navigate(selectedKey());
    }
    window.addEventListener('popstate', popped);
    return () => window.removeEventListener('popstate', popped);
  }, []);
  return (key: string | null) => {
    const url = new URL(window.location.href);
    if (key === selectedKey()) return;
    if (key) url.searchParams.set('configKey', key); else url.searchParams.delete('configKey');
    current.current += 1;
    pushPageEntry({ ...window.history.state, [positionKey]: current.current }, url);
  };
}
