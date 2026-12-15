import { Button } from '@heroui/react';

export default function ReportScopeBar({ all, focused, store, count, disabled, change, manage }: {
  all: boolean; focused: boolean; store: boolean; count: unknown; disabled: boolean;
  change: (focused: boolean) => void; manage?: () => void;
}) {
  return <div className="erp-scope-bar flex flex-wrap items-center gap-2" role="group" aria-label="经营范围">
    {store && <Button variant="ghost" aria-pressed={!focused} isDisabled={disabled} onPress={() => change(false)}>{all ? '整体经营' : '全店经营'}</Button>}
    <Button variant="ghost" aria-pressed={focused} isDisabled={disabled} onPress={() => change(true)}>
      <span aria-hidden="true">★</span>重点关注（{typeof count === 'number' ? count : '—'}）
    </Button>
    {manage && <Button size="sm" className="ml-auto" isDisabled={disabled} onPress={manage}>管理关注</Button>}
  </div>;
}
