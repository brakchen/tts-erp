import { useEffect, useRef, useState } from 'react';
import { ApiError, requestJson, scheduleReadDelay } from '../../shared/api/client';
import { commandFailure } from '../../shared/api/command-errors';
import { parseIdentityJson } from '../../shared/api/identity-json';
import { withinRequestLifetime } from '../../shared/api/request-lifetime';

interface PendingFact { path: string; id: string; kind: 'batch' | 'hold'; label: string }
interface Failure { message: string; needsCheck: boolean }
/** A command is never replayed. An ambiguous result can only be unlocked by its own read. */
export function useDailyCommand(root: string) {
  const [pending, setPending] = useState(false);
  const [cooldown, setCooldown] = useState(false);
  const [failure, setFailure] = useState<Failure>();
  const [fact, setFact] = useState<PendingFact>();
  const current = useRef<AbortController | undefined>(undefined);
  const busy = useRef(false); const uncertain = useRef(false); const deadline = useRef(0);
  const mounted = useRef(true); const cancelDelay = useRef<(() => void) | undefined>(undefined);
  useEffect(() => { mounted.current = true; return () => { mounted.current = false; current.current?.abort(); cancelDelay.current?.(); }; }, []);
  function rejected(error: unknown, mustCheck: boolean) {
    const message = commandFailure(error, {}).message;
    uncertain.current = mustCheck;
    setFailure({ message, needsCheck: mustCheck });
    const delay = error instanceof ApiError ? error.retryAfter ?? 0 : 0;
    if (delay > 0) {
      deadline.current = Math.max(deadline.current, performance.now() + delay * 1000);
      setCooldown(true); cancelDelay.current?.();
      cancelDelay.current = scheduleReadDelay(() => { if (mounted.current) setCooldown(false); }, deadline.current - performance.now());
    }
  }
  async function send<T>(path: string, body: Record<string, unknown>, decode: (value: unknown) => T, target: PendingFact): Promise<T | undefined> {
    if (busy.current || uncertain.current || performance.now() < deadline.current) return;
    const controller = new AbortController(); current.current = controller;
    busy.current = true; setPending(true); setFailure(undefined); setFact(target);
    try {
      const result = await withinRequestLifetime(controller, (signal) => requestJson<unknown>(root, path,
        { method: 'POST', body: JSON.stringify(body), signal }, parseIdentityJson));
      const data = decode(result.data);
      if (!mounted.current || current.current !== controller) return;
      setFact(undefined); return data;
    } catch (error: unknown) {
      if (mounted.current && current.current === controller) {
        const status = error instanceof ApiError ? error.status : undefined;
        rejected(error, status === undefined || status < 400 || status >= 500 || [404, 408, 409].includes(status));
      }
      return undefined;
    } finally {
      if (current.current === controller) { busy.current = false; current.current = undefined; if (mounted.current) setPending(false); }
    }
  }
  async function check<T>(decode: (value: unknown) => T): Promise<T | undefined> {
    if (!fact || busy.current || performance.now() < deadline.current) return;
    const controller = new AbortController(); current.current = controller; busy.current = true; setPending(true);
    try {
      const result = await withinRequestLifetime(controller, (signal) => requestJson<unknown>(root, fact.path, { method: 'GET', signal }, parseIdentityJson));
      const data = decode(result.data);
      if (!mounted.current || current.current !== controller) return;
      uncertain.current = false; setFailure(undefined); setFact(undefined); return data;
    } catch (error: unknown) {
      if (mounted.current && current.current === controller) rejected(error, true);
      return undefined;
    } finally {
      if (current.current === controller) { busy.current = false; current.current = undefined; if (mounted.current) setPending(false); }
    }
  }
  return { send, check, pending, cooldown, failure, fact, blocked: pending || cooldown || Boolean(failure?.needsCheck) };
}
