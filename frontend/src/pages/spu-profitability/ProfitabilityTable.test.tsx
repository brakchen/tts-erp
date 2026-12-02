import { expect, it } from 'vitest';
import { adDeliveryFormatter } from './ProfitabilityTable';

function cell(value: unknown) {
  return {
    getValue: () => value,
    getData: () => ({ spu_pk: '101', spu_id: 'TEST_SPU', title: null, status: null, main_image_url: null }),
    getField: () => 'ad_delivery',
  };
}

it('active：展示投放中，tooltip 带计划计数，无滞后后缀', () => {
  const el = adDeliveryFormatter(cell({
    code: 'active', label: '投放中', detail: null,
    activeCampaignCount: 1, linkedCampaignCount: 2, observedCampaignCount: 2,
    observedAt: '2026-12-01T10:00:00+00:00', isStale: false,
  }));
  expect(el.dataset.adDelivery).toBe('active');
  expect(el.textContent).toBe('投放中');
  expect(el.title).toContain('关联计划 2');
  expect(el.title).toContain('已同步 2');
  expect(el.title).toContain('投放中 1');
  expect(el.title).toContain('状态采集时间 2026-12-01T10:00:00+00:00');
  expect(el.querySelector('.erp-ad-delivery-stale')).toBeNull();
});

it('inactive：展示未投放与 detail，滞后时追加滞后标记', () => {
  const el = adDeliveryFormatter(cell({
    code: 'inactive', label: '未投放', detail: '已暂停×2',
    activeCampaignCount: 0, linkedCampaignCount: 2, observedCampaignCount: 2,
    observedAt: '2026-11-20T00:00:00+00:00', isStale: true,
  }));
  expect(el.dataset.adDelivery).toBe('inactive');
  expect(el.textContent).toBe('未投放（滞后）');
  expect(el.title).toContain('已暂停×2');
  expect(el.title).toContain('状态更新滞后');
  expect(el.querySelector('.erp-ad-delivery-stale')).not.toBeNull();
});

it('none/unobserved 与异常值：不崩溃，缺失字段回退', () => {
  const none = adDeliveryFormatter(cell({ code: 'none', label: '无投放记录' }));
  expect(none.dataset.adDelivery).toBe('none');
  expect(none.textContent).toBe('无投放记录');
  expect(none.title).toContain('关联计划 0');
  const fallback = adDeliveryFormatter(cell(null));
  expect(fallback.dataset.adDelivery).toBe('unknown');
  expect(fallback.textContent).toBe('—');
});
