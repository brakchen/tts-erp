import { Button } from '@heroui/react';

export default function ReportScopeBar({ focused, count, store, disabled, change, manage }: {
  focused: boolean; count: number | null; store: boolean; disabled: boolean;
  change: (focus: boolean) => void; manage?: () => void;
}) {
  return <div className="flex flex-wrap items-center gap-2" role="group" aria-label="经营范围">
    {store && <Button variant={!focused ? 'primary' : 'secondary'} aria-pressed={!focused}
      isDisabled={disabled} onPress={() => change(false)}>全店经营</Button>}
    <Button variant={focused ? 'primary' : 'secondary'} aria-pressed={focused}
      isDisabled={disabled} onPress={() => change(true)}>★ 重点关注（{count ?? '—'}）</Button>
    {manage && <Button variant="ghost" isDisabled={disabled} onPress={manage}>管理关注</Button>}
  </div>;
}
