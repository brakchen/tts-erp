import { cleanup, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { Toast, toastQueue } from '@heroui/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { PageProps } from '../../shared/contracts';
import VideoProviders from './index';

const bootstrap: PageProps['bootstrap'] = {
  rootPath: '/tts', pageId: 'video-providers', releaseId: 'TEST', navigation: [],
  roleCapabilities: { readwrite: true, admin: true },
};

const row = {
  id: 'aigate-east1', provider: 'aigate', enabled: true, concurrency: 2, priority: 10,
  config: { baseUrl: 'https://waas.aigate.cc', areaName: '华东一区', skuName: '5090-32GB', imageId: 'img-1', imageType: '1' },
  credential: {
    source: 'config_center', configured: true, secretName: 'vg-aigate-east1-3c45f9065fe5e568-api-key',
    fingerprint: 'fp_old', updatedAt: '2026-12-31T00:00:00Z', retired: false,
  },
  workflowBindings: { 'motion-sol16@1': 'wv-1' }, defaultWorkflows: ['motion-sol16@1'],
};

const json = (data: unknown, status = 200) => new Response(JSON.stringify(data), { status });

afterEach(() => { cleanup(); toastQueue.clear(); vi.unstubAllGlobals(); });

function mount() {
  return render(<><VideoProviders bootstrap={bootstrap} /><Toast.Provider /></>);
}

describe('video providers page', () => {
  it('lists providers and shows config-center credential metadata', async () => {
    const fetchMock = vi.fn(async (_url: string, _init?: RequestInit) => json({ items: [row] }));
    vi.stubGlobal('fetch', fetchMock);
    mount();
    expect(await screen.findByText('aigate-east1')).toBeVisible();
    expect(screen.getAllByText(/指纹 fp_old/).length).toBeGreaterThan(0);
    expect(screen.getByText('智算云扉 · https://waas.aigate.cc')).toBeVisible();
    expect(screen.getByText('绑定工作流：motion-sol16@1')).toBeVisible();
    expect(screen.getByDisplayValue('https://waas.aigate.cc')).toBeVisible();
    expect(fetchMock.mock.calls[0][0]).toContain('/tts/v2/video-generation/providers');
  });

  it('saves edited fields and writes the api key without echoing it', async () => {
    const user = userEvent.setup({ delay: null });
    const updated = {
      ...row, enabled: false, concurrency: 3,
      config: { ...row.config, areaName: '华南区' },
      credential: { ...row.credential, fingerprint: 'fp_new' },
    };
    const fetchMock = vi.fn(async (_url: string, init?: RequestInit) => (
      init?.method === 'PUT' ? json(updated) : json({ items: [row] })
    ));
    vi.stubGlobal('fetch', fetchMock);
    const { container } = mount();
    await screen.findByText('aigate-east1');
    const password = container.querySelector('input[type="password"]') as HTMLInputElement;
    await user.type(password, 'TEST_secret');
    const area = screen.getByDisplayValue('华东一区');
    await user.clear(area);
    await user.type(area, '华南区');
    await user.click(screen.getByRole('button', { name: '保存配置' }));
    await waitFor(() => expect(fetchMock.mock.calls.some(([, init]) => init?.method === 'PUT')).toBe(true));
    const call = fetchMock.mock.calls.find(([, init]) => init?.method === 'PUT');
    expect(call?.[0]).toContain('/tts/v2/video-generation/providers/aigate-east1');
    const body = JSON.parse(String(call?.[1]?.body));
    expect(body).toMatchObject({
      provider: 'aigate', concurrency: 2, priority: 10, enabled: true,
      config: { baseUrl: 'https://waas.aigate.cc', areaName: '华南区', skuName: '5090-32GB', imageId: 'img-1', imageType: '1' },
      apiKey: 'TEST_secret',
    });
    await waitFor(() => expect(password.value).toBe(''));
    expect(screen.queryByText('TEST_secret')).toBeNull();
  });

  it('creates a new provider profile with config-center api key', async () => {
    const user = userEvent.setup({ delay: null });
    const created = {
      id: 'aigate-new', provider: 'aigate', enabled: true, concurrency: 1, priority: 100,
      config: {}, credential: {
        source: 'config_center', configured: true, secretName: 'vg-aigate-new-485da1c1a3ef1ab5-api-key',
        fingerprint: 'fp_new', updatedAt: null, retired: false,
      },
      workflowBindings: {}, defaultWorkflows: [],
    };
    const fetchMock = vi.fn(async (_url: string, init?: RequestInit) => (
      init?.method === 'PUT' ? json(created) : json({ items: [] })
    ));
    vi.stubGlobal('fetch', fetchMock);
    const { container } = mount();
    await screen.findByText('暂无供应商配置。');
    await user.click(screen.getByRole('button', { name: '新建供应商' }));
    const idInput = container.querySelector('input[placeholder="例如 aigate-east1"]') as HTMLInputElement;
    await user.type(idInput, 'aigate-new');
    await user.click(screen.getByRole('checkbox', { name: '启用此供应商配置' }));
    const password = container.querySelector('input[type="password"]') as HTMLInputElement;
    await user.type(password, 'TEST_new_key');
    await user.click(screen.getByRole('button', { name: '保存配置' }));
    await waitFor(() => expect(fetchMock.mock.calls.some(([, init]) => init?.method === 'PUT')).toBe(true));
    const call = fetchMock.mock.calls.find(([, init]) => init?.method === 'PUT');
    expect(call?.[0]).toContain('/tts/v2/video-generation/providers/aigate-new');
    const body = JSON.parse(String(call?.[1]?.body));
    expect(body).toMatchObject({
      provider: 'aigate', config: {}, concurrency: 1, priority: 100, enabled: true, apiKey: 'TEST_new_key',
    });
  });
});
