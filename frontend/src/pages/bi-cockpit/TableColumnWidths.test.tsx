import { render, screen, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { ComparisonTable } from './ShopComparison';
import ForecastTables from './ForecastTables';
import { decodeOutstandingProfit } from './contracts';
import type { Comparison } from './comparison';
import { stubVirtualTableSizes } from '../../test/virtual-table-size-stub';

// 本文件断言虚拟化表格的列最小宽度：给 VirtualizedTable 子树装上固定视口尺寸。
stubVirtualTableSizes();

// 虚拟化表格按 1fr 均分列宽；不换行的金额、比率与状态列必须保留最小宽度，
// 否则内容会溢出自己的列并压到相邻单元格。
function columnWidth(table: HTMLElement, name: string) {
  const header = within(table).getByRole('columnheader', { name });
  const wrapper = header.closest('[role="presentation"]') as HTMLElement | null;
  return Number.parseFloat(wrapper?.style.width ?? '0');
}

const partial = {
  outstandingOrderCount: 12345, unbilledOrderCount: 8000, processingOrderCount: 4345,
  expectedFullLossOrderCount: '1234.56', expectedContributionCny: '1234567.89',
  stressContributionCny: '1111111.11', v14ContributionCny: '1200000.00',
  unbilledFullLossRate: '0.9876', unbilledContributionCny: '1234567.00',
  processingContributionCny: '123456.78',
  signedOutstandingOrderCount: 9000, signedUnbilledOrderCount: 6000, signedProcessingOrderCount: 3000,
  signedOutstandingContributionCny: '999999.99', signedUnbilledContributionCny: '888888.88',
  signedProcessingContributionCny: '777777.77', signedUnbilledFullLossRate: '0.9123',
  signedApplicationRiskOrderCount: 123, ageOver21OrderCount: 456, fallbackCostLineCount: 789,
  confirmedOrderCount: 12000, confirmationRate: '0.9833', pendingOrderCount: 200,
  provisionalOrderCount: 100, missingObservationCount: 45,
  matchedExpectedCny: '1123456.78', actualContributionCny: null, expectedMinusActualCny: null,
  stressMinusActualCny: null, v14MinusActualCny: null, matchedActualCny: '1100000.00',
  matchedExpectedMinusActualCny: '23456.78', matchedStressMinusActualCny: '-12345.67',
  matchedV14MinusActualCny: '-54321.09',
};
const run = {
  runId: '447f01ad-1649-4681-a688-f3359f941f55', modelVersion: 'stage-eb-v15', strategy: 'age_half',
  valuationBasis: 'as_of', isOfficial: true, cutoffExclusive: '2026-12-17T00:00:00+07:00',
  costAsOf: '2026-12-16T23:55:00+07:00', createdAt: '2026-12-17T01:10:00+07:00',
};
const snapshot = decodeOutstandingProfit({
  asOfDate: '2026-12-17', knownAt: '2026-12-18T02:00:00+00:00', currency: 'CNY',
  timeZone: 'Asia/Ho_Chi_Minh', run, runs: [run], totals: partial,
  rows: [
    { shopPk: 101, shopName: 'TEST_越南胡志明市第一郡旗舰直播专营官方授权店', ...partial },
    { shopPk: 102, shopName: 'TEST_河内美妆店', ...partial,
      outstandingOrderCount: 1, confirmedOrderCount: 1, pendingOrderCount: 0,
      provisionalOrderCount: 0, missingObservationCount: 0, confirmationRate: '1',
      actualContributionCny: '1234567.89', expectedMinusActualCny: '23456.78',
      stressMinusActualCny: '-12345.67', v14MinusActualCny: '-54321.09' },
  ],
});

const values = {
  gmv: '123456789.12', orders: '123456', adRoi: '123.45', breakeven: '123.45',
  ads: '12345678.90', procurement: '12345678.90', cost: '12345678.90',
  profit: '-12345678.90', forecast: '1234567.89',
};
const base = { defaultPriceLines: 1, missingSales: 0, unlinkedLines: 0, missingLossQuantities: 0, days: [] };
const comparison: Comparison = {
  defaultPurchaseUnitCost: '40',
  rows: [
    { ...base, name: '全部店铺', shopPk: null, current: values },
    { ...base, name: 'TEST_越南胡志明市第一郡旗舰直播专营官方授权店', shopPk: 101, current: values },
  ],
};

describe('bi-cockpit 虚拟化表格列最小宽度', () => {
  it('未结清利润各表给不换行的金额、比率与状态列保留最小宽度', () => {
    render(<ForecastTables snapshot={snapshot} />);
    const expected: [string, Record<string, number>][] = [
      ['各店预计最终利润', {
        '未结清单数': 88, '客观利润': 120, '保守利润': 120, '未出账': 120,
        '账单处理中': 112, '未出账全损率': 136, 'V14 对照': 120,
        '超 21 天单数': 96, '成本回退行数': 104,
      }],
      ['整批结算复盘', {
        '结算状态': 104, '确认覆盖率': 128, '整批实际利润': 112,
        '客观偏差': 112, '保守偏差': 104, 'V14 偏差': 104,
      }],
      ['部分确认批次 · 仅核对已确认订单', {
        '已确认单数': 88, '原客观预测': 120, '实际利润': 120,
        '客观偏差': 112, '保守偏差': 104, 'V14 偏差': 104,
      }],
      ['已签收订单', {
        '签收未结清': 112, '签收未出账': 112, '签收处理中': 112,
        '签收未出账全损率': 128, '售后申请风险单数': 128,
      }],
    ];
    for (const [tableName, widths] of expected) {
      const table = screen.getByRole('grid', { name: tableName });
      for (const [column, minWidth] of Object.entries(widths)) {
        expect(columnWidth(table, column), tableName + ' / ' + column).toBeGreaterThanOrEqual(minWidth);
      }
    }
  });

  it('店铺经营对比给金额列、ROI 列与店铺列保留最小宽度', () => {
    render(<ComparisonTable data={comparison} shopPk={null} loading={false} failed={false} />);
    const table = screen.getByRole('grid', { name: '店铺各项指标的本期值' });
    const widths: Record<string, number> = {
      '店铺': 136, 'GMV': 128, '预测净利': 120, '净利': 112,
      '广告成本': 112, '采购成本': 112, '总成本': 112, '广告保本 ROI': 96,
    };
    for (const [column, minWidth] of Object.entries(widths)) {
      expect(columnWidth(table, column), column).toBeGreaterThanOrEqual(minWidth);
    }
  });

  // 店铺列单元格不能设最大宽度：列宽由虚拟化布局决定，单元格被 max-w 截断时
  // 表头底色会比数据格宽出一截（390px 实测表头 171px、数据格 128px）。
  it('未结清利润各表的店铺列单元格不设最大宽度', () => {
    render(<ForecastTables snapshot={snapshot} />);
    const cell = within(screen.getByRole('grid', { name: '整批结算复盘' }))
      .getByRole('rowheader', { name: 'TEST_河内美妆店' });
    expect(cell.className).toMatch(/truncate/);
    expect(cell.className).not.toMatch(/max-w-/);
  });

  it('店铺经营对比的店铺列单元格不设最大宽度', () => {
    render(<ComparisonTable data={comparison} shopPk={null} loading={false} failed={false} />);
    const cell = within(screen.getByRole('grid', { name: '店铺各项指标的本期值' }))
      .getByRole('rowheader', { name: 'TEST_越南胡志明市第一郡旗舰直播专营官方授权店' });
    expect(cell.className).toMatch(/truncate/);
    expect(cell.className).not.toMatch(/max-w-/);
  });
});
