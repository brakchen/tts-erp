import { render, screen, within } from '@testing-library/react';
import { expect, it } from 'vitest';
import BatchRecords from './BatchRecords';
import type { Batch } from './contracts';
import { stubVirtualTableSizes } from '../../test/virtual-table-size-stub';

// 本文件断言虚拟化窗口：给 VirtualizedTable 子树装上固定视口尺寸。
stubVirtualTableSizes();
// 390 窄屏下网格按 min-w-[33rem]（528px）布局，4 列均分只有 132px。
for (const name of ['clientWidth', 'scrollWidth'] as const) {
  Object.defineProperty(HTMLElement.prototype, name, {
    configurable: true,
    get(this: HTMLElement) { return this.closest('[data-erp-virtual-table]') ? 528 : 0; },
  });
}

const batch = (id: string): Batch => ({
  id, mode: 'live', status: 'ACTIVE', error: null, total: 486,
  counts: { SUCCEEDED: 486 }, groups: [{ path: '成果/TEST/' + id + '.mp4', total: 486, succeeded: 486 }],
  costs: {}, unknownCostTasks: 0,
});
const noop = () => {};

it('批次记录的成片进度列保留最小宽度，486 / 486 不溢出到状态列', async () => {
  render(<BatchRecords batches={[batch('TEST_batch_1')]} loading={false} error="" canWrite busy={false} offset={0}
    onPage={noop} onDetail={noop} onStart={noop} onPause={noop} />);
  const grid = await screen.findByRole('grid', { name: '批次记录' });
  const header = within(grid).getByRole('columnheader', { name: '成片进度' });
  const wrapper = header.closest<HTMLElement>('[role="presentation"]');
  expect(Number.parseFloat(wrapper?.style.width ?? '')).toBeGreaterThanOrEqual(152);
});
