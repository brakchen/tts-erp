import { useState } from 'react';
import { fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import RuntimeConfigs from './index';
import type { PageCapabilities } from '../../shared/contracts';

vi.mock('./BusinessConfigs', () => ({ default: ({ onNavigationBlockedChange }: { onNavigationBlockedChange: (value: boolean) => void }) => {
  const [blocked, setBlocked] = useState(false);
  return <button type="button" onClick={() => { setBlocked(!blocked); onNavigationBlockedChange(!blocked); }}>TEST 业务配置</button>;
} }));
vi.mock('../intercept-configs', () => ({ default: () => <p>TEST 拦截配置</p> }));
const pages: PageCapabilities = { runtimeConfigs: true, interceptConfigs: true, interceptStats: false, interceptRequests: false };
const bootstrap = { rootPath: '/tts', pageId: 'runtime-configs', navigation: [], releaseId: 'TEST', roleCapabilities: { readwrite: true, admin: false }, pageCapabilities: pages };
beforeEach(() => window.history.replaceState(null, '', '/tts/v2/pages/runtime-configs'));
afterEach(() => window.history.replaceState(null, '', '/'));

describe('runtime config sections', () => {
  it('opens only the requested section, retaining a single shared tab list', () => {
    window.history.replaceState(null, '', '/tts/v2/pages/runtime-configs?section=intercept'); render(<RuntimeConfigs bootstrap={bootstrap} />);
    expect(screen.getByText('TEST 拦截配置')).toBeVisible(); expect(screen.queryByText('TEST 业务配置')).toBeNull(); expect(screen.getAllByRole('tablist')).toHaveLength(1);
  });
  it.each([[true, false], [false, true]])('does not mount an unauthorized configuration surface: business %s intercept %s', (runtimeConfigs, interceptConfigs) => {
    render(<RuntimeConfigs bootstrap={{ ...bootstrap, pageCapabilities: { ...pages, runtimeConfigs, interceptConfigs } }} />);
    expect(Boolean(screen.queryByText('TEST 业务配置'))).toBe(runtimeConfigs); expect(Boolean(screen.queryByText('TEST 拦截配置'))).toBe(interceptConfigs);
    expect(screen.getAllByRole('tab')).toHaveLength(1);
  });
  it('blocks switching sections during a submission or result verification', () => {
    render(<RuntimeConfigs bootstrap={bootstrap} />); fireEvent.click(screen.getByText('TEST 业务配置'));
    expect(screen.getByRole('tab', { name: '拦截配置' })).toHaveAttribute('aria-disabled', 'true');
    fireEvent.click(screen.getByText('TEST 业务配置')); expect(screen.getByRole('tab', { name: '拦截配置' })).not.toHaveAttribute('aria-disabled', 'true');
  });
  it('fails closed when page visibility hints are absent', () => {
    render(<RuntimeConfigs bootstrap={{ ...bootstrap, pageCapabilities: undefined }} />); expect(screen.queryByRole('tablist')).toBeNull(); expect(screen.getByText(/没有运行配置/)).toBeVisible();
  });
});
