import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { Toast, toastQueue } from '@heroui/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { decodeOutstandingProfit, type ForecastMetrics, type ForecastRun } from './contracts';
import { reportingDate } from '../../shared/reporting-time';
import OutstandingProfit from './OutstandingProfit';
import { stubVirtualTableSizes } from '../../test/virtual-table-size-stub';

// 本文件断言虚拟化窗口：给 VirtualizedTable 子树装上固定视口尺寸。
stubVirtualTableSizes();

const shop = { id: 7, shop_id: 'TEST_7', account_name: 'TEST_甲店', shop_alias: null, platform: 'tiktok', region: 'VN' };
const official: ForecastRun = {
  runId: '447f01ad-1649-4681-a688-f3359f941f55', modelVersion: 'stage-eb-v15', strategy: 'age_half',
  valuationBasis: 'as_of', isOfficial: true, cutoffExclusive: '2026-12-12T00:00:00+07:00',
  costAsOf: '2026-12-11T23:55:00+07:00', createdAt: '2026-12-12T01:10:00+07:00',
};
const restated: ForecastRun = {
  ...official, runId: 'a317b466-57cc-40a3-b3e8-d588beb073a6', isOfficial: false, valuationBasis: 'restated',
  costAsOf: '2026-12-13T00:00:00+07:00', createdAt: '2026-12-13T01:10:00+07:00',
};

const partial: ForecastMetrics = {
  outstandingOrderCount: 3, unbilledOrderCount: 2, processingOrderCount: 1, expectedFullLossOrderCount: '0.5',
  expectedContributionCny: '128.85', stressContributionCny: '103.20', v14ContributionCny: '100.02',
  unbilledFullLossRate: '0.25', unbilledContributionCny: '100.00', processingContributionCny: '28.85',
  signedOutstandingOrderCount: 2, signedUnbilledOrderCount: 1, signedProcessingOrderCount: 1,
  signedOutstandingContributionCny: '66.85', signedUnbilledContributionCny: '38.00',
  signedProcessingContributionCny: '28.85', signedUnbilledFullLossRate: '0.08',
  signedApplicationRiskOrderCount: 1, ageOver21OrderCount: 1, fallbackCostLineCount: 2,
  confirmedOrderCount: 1, confirmationRate: '0.33333333',
  pendingOrderCount: 1, provisionalOrderCount: 1, missingObservationCount: 0,
  matchedExpectedCny: '38.00',
  actualContributionCny: null, expectedMinusActualCny: null, stressMinusActualCny: null, v14MinusActualCny: null,
  matchedActualCny: '37.12', matchedExpectedMinusActualCny: '0.88', matchedStressMinusActualCny: '-1.22',
  matchedV14MinusActualCny: null,
};

const base = {
  asOfDate: '2026-12-11', knownAt: '2026-12-23T00:00:00Z', currency: 'CNY', timeZone: 'Asia/Ho_Chi_Minh',
  run: null, runs: [restated], totals: null, rows: [],
};

function response(metrics: ForecastMetrics = partial, run = official) {
  return { ...base, run, runs: [restated, official], totals: metrics, rows: [{ ...metrics, shopPk: 7, shopName: 'TEST_甲店' }] };
}

function page() {
  render(<><OutstandingProfit rootPath="/tts" shops={[shop]} initialShopPk={null} /><Toast.Provider /></>);
}
function shopRow(table: RegExp) {
  return within(within(screen.getByRole('grid', { name: table })).getByRole('row', { name: /TEST_甲店/ }));
}

afterEach(() => { toastQueue.clear(); vi.unstubAllGlobals(); vi.useRealTimers(); });

describe('未结清利润', () => {
  it('selects the current Vietnam hourly pool and returns to the close immediately', async () => {
    const hourly = { ...official, isOfficial: false, isIntraday: true };
    const fetchMock = vi.fn(async (url: string) => {
      const day = new URL(url, location.origin).searchParams.get('as_of_date');
      return Response.json(day ? { ...response(partial, hourly), runs: [hourly], asOfDate: day } : response());
    });
    vi.stubGlobal('fetch', fetchMock);
    page();
    await screen.findByText('正式批次');
    const today = reportingDate(new Date());
    await userEvent.click(screen.getByRole('button', { name: '今日动态预测' }));
    expect(await screen.findByText('盘中批次')).toBeVisible();
    expect(screen.getByLabelText('越南收盘日期')).toHaveValue(today);
    expect(String(fetchMock.mock.calls.at(-1)?.[0])).toContain(`as_of_date=${today}`);
    await userEvent.click(screen.getByRole('button', { name: '昨日收盘' }));
    expect(await screen.findByText('正式批次')).toBeVisible();
    expect(String(fetchMock.mock.calls.at(-1)?.[0])).toBe('/tts/v2/bi/outstanding-profit');
  });

  it('uses one Vietnam day across midnight for the today shortcut', async () => {
    vi.useFakeTimers({ toFake: ['Date'] });
    vi.setSystemTime(new Date('2026-12-31T16:59:59Z'));
    const hourly = { ...official, isOfficial: false, isIntraday: true };
    const fetchMock = vi.fn(async (url: string) => {
      const day = new URL(url, location.origin).searchParams.get('as_of_date');
      return Response.json(day ? { ...response(partial, hourly), runs: [hourly], asOfDate: day } : response());
    });
    vi.stubGlobal('fetch', fetchMock);
    page();
    await screen.findByText('正式批次');
    const checkDay = async (day: string) => {
      await userEvent.click(screen.getByRole('button', { name: '今日动态预测' }));
      await waitFor(() => expect(String(fetchMock.mock.calls.at(-1)?.[0])).toContain(`as_of_date=${day}`));
      expect(await screen.findByText('盘中批次')).toBeVisible();
      expect(screen.getByLabelText('越南收盘日期')).toHaveValue(day);
    };
    await checkDay('2026-12-31');
    vi.setSystemTime(new Date('2026-12-31T17:00:00Z'));
    await checkDay('2027-01-01');
  });

  it('resets an inapplicable run on shortcuts and keeps the uncommitted shop draft', async () => {
    const secondShop = { ...shop, id: 8, shop_id: 'TEST_8', account_name: 'TEST_乙店' };
    const fetchMock = vi.fn(async (url: string) => {
      const params = new URL(url, location.origin).searchParams;
      const day = params.get('as_of_date');
      const runId = params.get('run_id');
      const shopPk = params.get('shop_pk');
      const withShop = (data: ReturnType<typeof response>) => shopPk
        ? { ...data, rows: [{ ...partial, shopPk: Number(shopPk), shopName: 'TEST_乙店' }] }
        : data;
      if (runId === restated.runId) {
        return Response.json(withShop({ ...response(partial, restated), asOfDate: day ?? base.asOfDate }));
      }
      if (day) return Response.json(withShop({ ...response(), asOfDate: day }));
      return Response.json(base);
    });
    vi.stubGlobal('fetch', fetchMock);
    render(<><OutstandingProfit rootPath="/tts" shops={[shop, secondShop]} initialShopPk={null} /><Toast.Provider /></>);
    expect(await screen.findByText(/暂无正式预测/)).toBeVisible();
    await userEvent.click(screen.getByRole('button', { name: /预测批次/ }));
    await userEvent.click(screen.getByRole('option', { name: /重估/ }));
    expect(await screen.findByText('重估批次')).toBeVisible();
    expect(String(fetchMock.mock.calls.at(-1)?.[0])).toContain(`run_id=${restated.runId}`);

    // 只改店铺草稿，不提交。
    await userEvent.click(screen.getByRole('button', { name: /店铺/ }));
    await userEvent.click(screen.getByRole('option', { name: /TEST_乙店/ }));
    const today = reportingDate(new Date());
    const before = fetchMock.mock.calls.length;
    await userEvent.click(screen.getByRole('button', { name: '今日动态预测' }));
    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(before + 1));
    const shortcutUrl = String(fetchMock.mock.calls.at(-1)?.[0]);
    expect(shortcutUrl).toContain(`as_of_date=${today}`);
    expect(shortcutUrl).not.toContain('run_id=');
    expect(shortcutUrl).not.toContain('shop_pk=');
    expect(await screen.findByText('正式批次')).toBeVisible();

    // 未提交的店铺草稿仍保留，点「查询」才应用。
    await userEvent.click(screen.getByRole('button', { name: '查询' }));
    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(before + 2));
    expect(String(fetchMock.mock.calls.at(-1)?.[0])).toContain('shop_pk=8');
  });
  it('keeps partial-order reconciliation separate from full-batch values', async () => {
    const fetchMock = vi.fn(async (_url: string) => Response.json(response()));
    vi.stubGlobal('fetch', fetchMock);
    page();
    await screen.findByRole('grid', { name: '各店预计最终利润' });
    expect(fetchMock.mock.calls[0][0]).toBe('/tts/v2/bi/outstanding-profit');
    expect(screen.getByLabelText('越南收盘日期')).toHaveValue('2026-12-11');
    expect(screen.getByText(/生成于/)).toHaveTextContent(
      '生成于 2026/12/12 01:10 · 成本截至 2026/12/11 23:55 · 结算核对截至 2026/12/23 07:00 · 越南时间（UTC+7）',
    );
    const totals = within(screen.getByRole('grid', { name: '各店预计最终利润' })).getByRole('row', { name: /总计/ });
    expect(totals).toHaveTextContent('¥128.85');
    for (const value of ['¥128.85', '¥103.20', '¥100.02', '25.00%', '¥28.85']) {
      expect(shopRow(/各店预计/).getByText(value)).toBeVisible();
    }
    expect(shopRow(/已签收订单/).getByText('8.00%')).toBeVisible();
    expect(shopRow(/已签收订单/).getByText('¥38.00')).toBeVisible();
    const full = shopRow(/整批结算/);
    expect(full.getByText('部分确认')).toBeVisible();
    expect(full.getByText('33.33%')).toBeVisible();
    expect(full.queryByText('—')).toBeNull();
    expect(screen.queryByRole('columnheader', { name: '整批实际利润' })).toBeNull();
    const matched = shopRow(/仅核对已确认订单/);
    expect(matched.getByText('¥38.00')).toBeVisible();
    expect(matched.getByText('¥37.12')).toBeVisible();
    expect(matched.getByText('+¥0.88')).toBeVisible();
    expect(matched.getByText('-¥1.22')).toBeVisible();
    expect(matched.getByText('—')).toBeVisible();
  });

  it('explains the forecast on hover and opens the same help on press', async () => {
    vi.stubGlobal('fetch', async () => Response.json(response()));
    page();
    const button = await screen.findByRole('button', { name: '成本回退行数' });
    const user = userEvent.setup({ delay: null });
    await user.hover(document.body);
    await user.hover(button);
    expect(await screen.findByRole('tooltip')).toHaveTextContent('一笔订单可能有多行');
    await user.click(button);
    expect(await screen.findByRole('dialog')).toHaveTextContent('店铺中位价或默认价');
    await user.keyboard('{Escape}');
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
  });

  it('shows current waiting reasons even before the first confirmation', async () => {
    vi.stubGlobal('fetch', async () => Response.json(response({
      ...partial, confirmedOrderCount: 0, confirmationRate: '0', missingObservationCount: 1,
      matchedExpectedCny: null, matchedActualCny: null, matchedExpectedMinusActualCny: null,
      matchedStressMinusActualCny: null,
    })));
    page();
    const review = within(await screen.findByRole('grid', { name: '整批结算复盘' }));
    expect(screen.getByText(/可选择更早的收盘日期/)).toBeVisible();
    for (const name of ['待出账', '有账待核', '缺少记录']) {
      expect(review.getByRole('columnheader', { name })).toBeVisible();
    }
    expect(shopRow(/整批结算/).getByText('0.00%')).toBeVisible();
    expect(review.queryByText('—')).toBeNull();
    expect(screen.queryByRole('grid', { name: /仅核对/ })).toBeNull();
  });

  it('includes fully confirmed shops in the partial batch breakdown', async () => {
    const data = response();
    data.rows = [
      { ...data.rows[0], outstandingOrderCount: 1, confirmationRate: '1', pendingOrderCount: 0,
        provisionalOrderCount: 0, actualContributionCny: '37.12', expectedMinusActualCny: '0.88', stressMinusActualCny: '-1.22' },
      { ...partial, shopPk: 8, shopName: 'TEST_乙店', outstandingOrderCount: 2, confirmedOrderCount: 0,
        confirmationRate: '0', matchedExpectedCny: null, matchedActualCny: null, matchedExpectedMinusActualCny: null,
        matchedStressMinusActualCny: null },
    ];
    vi.stubGlobal('fetch', async () => Response.json(data));
    page();
    const table = await screen.findByRole('grid', { name: /仅核对/ });
    expect(shopRow(/整批结算/).getByText('¥37.12')).toBeVisible();
    expect(shopRow(/仅核对/).getByText('¥37.12')).toBeVisible();
    expect(within(table).queryByText('TEST_乙店')).toBeNull();
  });

  it('requires explicit selection of a restatement and resets it for another day or shop', async () => {
    const fetchMock = vi.fn(async (url: string) => Response.json(url.includes('run_id=')
      ? response(partial, restated) : { ...base, asOfDate: url.includes('2026-12-10') ? '2026-12-10' : base.asOfDate }));
    vi.stubGlobal('fetch', fetchMock);
    page();
    expect(await screen.findByText(/暂无正式预测/)).toBeVisible();
    expect(screen.queryByText('¥0.00')).toBeNull();
    expect(fetchMock).toHaveBeenCalledTimes(1);
    await userEvent.click(screen.getByRole('button', { name: /预测批次/ }));
    await userEvent.click(screen.getByRole('option', { name: /重估/ }));
    expect(await screen.findByText('重估批次')).toBeVisible();
    expect(fetchMock.mock.calls[1][0]).toContain('as_of_date=2026-12-11&run_id=' + restated.runId);
    await userEvent.click(screen.getByRole('button', { name: /店铺/ }));
    await userEvent.click(screen.getByRole('option', { name: /TEST_甲店/ }));
    fireEvent.change(screen.getByLabelText('越南收盘日期'), { target: { value: '2026-12-10' } });
    expect(fetchMock).toHaveBeenCalledTimes(2);
    await userEvent.click(screen.getByRole('button', { name: '查询' }));
    expect(await screen.findByText(/2026-12-10.*暂无正式预测/)).toBeVisible();
    expect(fetchMock.mock.calls[2][0]).toBe('/tts/v2/bi/outstanding-profit?as_of_date=2026-12-10&shop_pk=7');
    expect(screen.queryByRole('grid')).toBeNull();
  });

  it('shows actuals and all three forecast deltas after complete confirmation', async () => {
    vi.stubGlobal('fetch', async () => Response.json(response({
      ...partial, confirmedOrderCount: 3, confirmationRate: '1', actualContributionCny: '112.10',
      pendingOrderCount: 0, provisionalOrderCount: 0,
      expectedMinusActualCny: '16.75', stressMinusActualCny: '-8.90', v14MinusActualCny: '-12.08',
    })));
    page();
    await screen.findByRole('grid', { name: '整批结算复盘' });
    const full = shopRow(/整批结算/);
    for (const text of ['全部确认', '100.00%', '¥112.10', '+¥16.75', '-¥8.90', '-¥12.08']) {
      expect(full.getByText(text)).toBeVisible();
    }
    expect(screen.queryByRole('grid', { name: /仅核对/ })).toBeNull();
  });

  it('distinguishes a covered empty shop and null rates from a missing run', async () => {
    const zero = Object.fromEntries(Object.entries(partial).map(([key, value]) =>
      [key, typeof value === 'number' ? 0 : key.endsWith('Rate') || key.startsWith('matched') || value === null ? null : '0.00']));
    vi.stubGlobal('fetch', async () => Response.json(response(zero as ForecastMetrics)));
    page();
    await screen.findByRole('grid', { name: '整批结算复盘' });
    expect(shopRow(/整批结算/).getByText('无未结清订单')).toBeVisible();
    expect(shopRow(/各店预计/).getAllByText('¥0.00').length).toBeGreaterThan(0);
    expect(shopRow(/各店预计/).getByText('—')).toBeVisible();
    expect(screen.queryByText('0.00%')).toBeNull();
  });

  it('rejects inconsistent partial actuals, missing rates and non-decimal amounts', () => {
    for (const invalid of [{ pendingOrderCount: 2 }, { actualContributionCny: '1.00' }, { unbilledFullLossRate: undefined }, { stressContributionCny: 23 }]) {
      expect(() => decodeOutstandingProfit({ ...response(), totals: { ...partial, ...invalid } })).toThrow();
    }
  });

  it('cancels obsolete requests and ignores late results', async () => {
    let resolve!: (response: Response) => void;
    const first = new Promise<Response>(done => { resolve = done; });
    const fetchMock = vi.fn((_url: string, _init: RequestInit) => first)
      .mockImplementationOnce(() => first).mockImplementationOnce(async () => Response.json({ ...base, asOfDate: '2026-12-10' }));
    vi.stubGlobal('fetch', fetchMock);
    page();
    await waitFor(() => expect(fetchMock).toHaveBeenCalledOnce());
    fireEvent.change(screen.getByLabelText('越南收盘日期'), { target: { value: '2026-12-10' } });
    await userEvent.click(screen.getByRole('button', { name: '查询' }));
    expect(await screen.findByText(/2026-12-10.*暂无正式预测/)).toBeVisible();
    expect(fetchMock.mock.calls[0][1].signal?.aborted).toBe(true);
    await act(async () => { resolve(Response.json(response())); });
    expect(screen.queryByRole('grid')).toBeNull();
  });

  it('respects a retry delay and leaves a manual action for transient errors', async () => {
    const fetchMock = vi.fn(async () => new Response(null, { status: 429, headers: { 'Retry-After': '60' } }))
      .mockImplementationOnce(async () => new Response(null, { status: 503 }));
    vi.stubGlobal('fetch', fetchMock);
    page();
    await userEvent.click(await screen.findByRole('button', { name: '重试' }));
    expect(await screen.findByText(/60 秒后重试/)).toBeVisible();
    expect(screen.getByRole('button', { name: '查询' })).toBeDisabled();
    expect(screen.getByRole('button', { name: '昨日收盘' })).toBeDisabled();
    expect(screen.getByRole('button', { name: '今日动态预测' })).toBeDisabled();
    await userEvent.click(screen.getByRole('button', { name: '今日动态预测' }));
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });

  it('virtualizes the forecast tables and unmounts rows outside the viewport', async () => {
    const data = response();
    data.rows = Array.from({ length: 60 }, (_, index) => ({
      ...partial, shopPk: 100 + index, shopName: `TEST_店_${index}`,
    }));
    vi.stubGlobal('fetch', async () => Response.json(data));
    page();
    const grid = await screen.findByRole('grid', { name: '各店预计最终利润' });
    expect(grid).toHaveAttribute('aria-rowcount', '62');
    const renderedRows = within(grid).getAllByRole('row');
    expect(renderedRows.length).toBeGreaterThan(1);
    expect(renderedRows.length).toBeLessThan(61);
    expect(await within(grid).findByRole('rowheader', { name: 'TEST_店_0' })).toBeVisible();
    expect(within(grid).queryByRole('rowheader', { name: 'TEST_店_59' })).toBeNull();
  });
});
