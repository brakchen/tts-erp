import { Button, Tooltip } from '@heroui/react';

export default function Hint({ label, detail }: { label: string; detail: string }) {
  return <Tooltip delay={200} closeDelay={100}>
    <Button variant="ghost" size="sm" aria-label={label}
      className="h-auto min-w-0 cursor-help rounded-sm px-0.5 py-0 text-inherit underline decoration-dotted underline-offset-4">
      {label}
    </Button>
    <Tooltip.Content placement="top" className="max-w-[min(22rem,85vw)] whitespace-pre-line text-sm leading-relaxed">
      {detail}
    </Tooltip.Content>
  </Tooltip>;
}
