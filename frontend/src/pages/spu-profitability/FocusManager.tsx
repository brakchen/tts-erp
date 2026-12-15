import { Button, Modal } from '@heroui/react';
import Selection from './Selection';
import type { useFocusedSpus } from './useFocusedSpus';

export default function FocusManager({root,shop,name,close,enter,canWrite,blocked,fence,save}: {
  root:string;shop:string;name:string;close:()=>void;enter:()=>void;canWrite:boolean;blocked:boolean;
  fence:{current:number};save:ReturnType<typeof useFocusedSpus>['save'];
}) {
  return <Modal.Backdrop isOpen onOpenChange={open=>{if(!open) close();}}>
    <Modal.Container className="erp-focus-drawer"><Modal.Dialog>
      <Modal.Header><Modal.Heading>管理关注 · {name}</Modal.Heading>
        <Button variant="ghost" onPress={close}>关闭</Button></Modal.Header>
      <Modal.Body>
        <p>本店成员共享名单。搜索本店目录，或粘贴最多 500 个 ID，支持空格、逗号和换行。</p>
        <Selection root={root} shopPk={shop} focused applied={[]} canWrite={canWrite}
          blocked={blocked} fence={fence} onApply={()=>{}} onFocused={()=>{}} save={save}/>
      </Modal.Body>
      <Modal.Footer><Button onPress={enter}>查看关注大盘</Button></Modal.Footer>
    </Modal.Dialog></Modal.Container>
  </Modal.Backdrop>;
}
