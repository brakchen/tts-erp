import { afterEach, expect, it, vi } from 'vitest';
import { lazyLoader, startupRecovery } from './page-loader';

vi.mock('../pages/dashboard', () => { throw new Error('TEST_stale_chunk'); });
vi.mock('../pages/shops', () => ({ default: () => null }));

afterEach(() => { sessionStorage.clear(); });

it('reloads once for a stale chunk, then lets the failure reach the boundary', async () => {
  const reload = vi.spyOn(startupRecovery, 'reload').mockImplementation(() => {});
  void lazyLoader('dashboard')();
  await vi.waitFor(() => expect(reload).toHaveBeenCalledTimes(1));
  expect(sessionStorage.getItem('erp-chunk-reload')).toBe('1');
  // The guarded retry surfaces the import failure to the boundary instead of looping.
  await expect(lazyLoader('dashboard')()).rejects.toThrow();
  expect(reload).toHaveBeenCalledTimes(1);
});

it('clears the reload guard once any page module loads again', async () => {
  sessionStorage.setItem('erp-chunk-reload', '1');
  await expect(lazyLoader('shops')()).resolves.toBeTruthy();
  expect(sessionStorage.getItem('erp-chunk-reload')).toBeNull();
});

it('keeps the unknown-page error synchronous', () => {
  expect(() => lazyLoader('TEST_unknown')).toThrow('当前页面未提供前端模块');
});
