import { useState } from 'react';
import { Button, Modal, Tooltip } from '@heroui/react';

export default function Hint({ label, detail }: { label: string; detail: string }) {
  const [open, setOpen] = useState(false);
  return <>
      <Tooltip isDisabled={open} delay={200} closeDelay={100}>
      <Button variant="ghost" size="sm" aria-label={label} aria-haspopup="dialog" onPress={() => setOpen(true)}
        className="h-auto min-w-0 cursor-help rounded-sm px-0.5 py-0 text-inherit underline decoration-dotted underline-offset-4">
        {label}
      </Button>
      <Tooltip.Content placement="top" className="max-w-[min(22rem,85vw)] whitespace-pre-line text-sm leading-relaxed">
        {detail}
    </Tooltip.Content>
    </Tooltip>
    {open && <Modal.Backdrop isOpen onOpenChange={setOpen}>
      <Modal.Container><Modal.Dialog>
        <Modal.CloseTrigger aria-label="关闭说明" />
        <Modal.Header><Modal.Heading>{label}</Modal.Heading></Modal.Header>
        <Modal.Body><p className="whitespace-pre-line">{detail}</p></Modal.Body>
      </Modal.Dialog></Modal.Container>
    </Modal.Backdrop>}
  </>;
}
