import { Disclosure } from '@heroui/react';
import { safeRequestId, type Comparison } from './contracts';
export default function ComparisonNotes({ meta }: { meta: Comparison['meta'] }) {
  return <Disclosure className="rounded-xl border p-4"><Disclosure.Heading><Disclosure.Trigger>对比口径与限制<Disclosure.Indicator /></Disclosure.Trigger></Disclosure.Heading><Disclosure.Content><Disclosure.Body className="space-y-3 pt-3">
    <p>{meta.windowDays === 3 ? '3 天用于观察近期变化，易受少量订单和投放节奏影响，有短期波动；不单独代表持续改善或恶化。' : '7 天为主参考，覆盖完整星期，但累计订单不等于两期样本充分；3 天与 7 天方向可不同。'}</p>
    <p>无单但有广告费的记录保留并重点标注；ROI 可计算的正数、零和负数均正常展示，不可计算时显示原因。变化为展示值，不构成经营决策。</p>
    <p>完整范围按 SPU 去重，每期订单跨 SPU 全局去重，不是当前页或行级订单相加。</p>
    <p>可查历史日期；刷新只重新读取，不触发同步。</p>
    {meta.warnings.map((note, index) => <p key={index}>{note}</p>)}
    <p>请求编号：{safeRequestId(meta.requestId) || '未提供'}</p>
  </Disclosure.Body></Disclosure.Content></Disclosure>;
}
