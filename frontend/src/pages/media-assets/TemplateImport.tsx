import { useEffect, useRef, useState } from 'react';
import { Button, Label, Modal } from '@heroui/react';
import { useProgressToast } from '../../shared/read-toast';
import { collectTemplateGroups } from './template-import';
import { decodeMediaPack } from './contracts';
import { uploadVideo, videoTypes, type UploadQueueItem } from './media-upload';
import { ActionError, DiscardDialog, MediaAria, mediaWrite, useLeaveGuard, useMediaAction, useRestoreFocus } from './media-ui';

type DraftClip = UploadQueueItem & { id: string };
type DraftGroup = {
  key: string;
  packName: string;
  files: DraftClip[];
  creationToken: string;
  packId?: string;
};

export default function TemplateImport({ root, onClose }: {
  root: string;
  onClose: (uploaded: boolean) => void;
}) {
  const [groups, setGroups] = useState<DraftGroup[]>([]);
  const [ignored, setIgnored] = useState(0);
  const [oversize, setOversize] = useState<string[]>([]);
  const [failureContext, setFailureContext] = useState('');
  const [stopped, setStopped] = useState(false);
  const [started, setStarted] = useState(false);
  const [readyCount, setReadyCount] = useState(0);
  const [completed, setCompleted] = useState(0);
  const [transferStatus, setTransferStatus] = useState('');
  const [discard, setDiscard] = useState(false);
  const input = useRef<HTMLInputElement>(null);
  const transfer = useRef<AbortController | undefined>(undefined);
  const cancelled = useRef(false);
  const action = useMediaAction();
  const total = groups.reduce((sum, group) => sum + group.files.length, 0);
  const invalid = groups.some((group) => !group.packName.trim() || group.packName.length > 80 || group.files.length > 200);
  const finished = groups.length > 0 && completed === groups.length;
  const locked = action.pending || started;
  useProgressToast(action.pending ? transferStatus : '');
  useLeaveGuard((groups.length > 0 && !finished) || action.pending);
  useRestoreFocus();
  useEffect(() => () => {
    cancelled.current = true;
    transfer.current?.abort();
  }, []);

  function chooseFiles(files: File[]) {
    const result = collectTemplateGroups(files);
    setIgnored(result.ignored);
    setOversize(result.oversize);
    setFailureContext('');
    setStopped(false);
    setGroups(result.groups.map((group) => ({
      key: `${group.category}/${group.template}`,
      packName: group.packName,
      creationToken: crypto.randomUUID(),
      files: group.files.map((file) => ({ file, id: `${group.category}/${group.template}/${file.name}` })),
    })));
    setStarted(false);
    setReadyCount(0);
    setCompleted(0);
    action.clearError();
  }

  function move(key: string, index: number, delta: number) {
    setGroups((current) => current.map((group) => {
      if (group.key !== key) return group;
      const files = [...group.files];
      [files[index], files[index + delta]] = [files[index + delta], files[index]];
      return { ...group, files };
    }));
  }

  function removeGroup(key: string) {
    setFailureContext('');
    action.clearError();
    const remaining = groups.filter((entry) => entry.key !== key);
    setGroups(remaining);
    setReadyCount(remaining.reduce((sum, entry) => sum + entry.files.filter((clip) => clip.readyId).length, 0));
  }

  function close() {
    if (action.pending) return;
    if (finished) onClose(completed > 0);
    else if (groups.length) setDiscard(true);
    else onClose(false);
  }

  function run() {
    if (action.pending || invalid || !groups.length || !total) return;
    cancelled.current = false;
    setStarted(true);
    setStopped(false);
    setFailureContext('');
    action.clearError();
    const checkpoint = () => {
      if (cancelled.current) throw new Error('导入已停止');
    };
    void action.run(async () => {
      let context = '';
      try {
        for (const group of groups) {
          if (group.packId) continue;
          for (const item of group.files) {
            if (item.readyId) continue;
            context = `${group.packName} / ${item.file.name}`;
            checkpoint();
            const controller = new AbortController();
            transfer.current = controller;
            setTransferStatus('正在上传 ' + item.file.name + '…');
            await uploadVideo(root, item, controller, (percent) => setTransferStatus(
              percent === 100 ? '正在确认入库 ' + item.file.name + '…' : '正在上传 ' + item.file.name + ' · ' + percent + '%'
            ));
            setReadyCount(groups.reduce((sum, entry) => sum + entry.files.filter((clip) => clip.readyId).length, 0));
          }
          context = group.packName;
          checkpoint();
          const result = await mediaWrite(root, '/packs', 'POST', decodeMediaPack, {
            name: group.packName,
            assetIds: group.files.map((item) => item.readyId!),
            creationToken: group.creationToken,
          });
          if (result.name !== group.packName || String(result.videoCount) !== String(group.files.length)) {
            throw new Error('素材包导入结果不符');
          }
          group.packId = result.packId;
          setCompleted(groups.filter((entry) => entry.packId).length);
          checkpoint();
        }
      } catch (failure) {
        if (cancelled.current) {
          setStopped(true);
          action.clearError();
          return;
        }
        setFailureContext(context);
        throw failure;
      } finally {
        transfer.current = undefined;
        setTransferStatus('');
      }
    });
  }

  return <>
    <Modal.Backdrop isOpen isDismissable={false} isKeyboardDismissDisabled={action.pending || discard}
      onOpenChange={(open) => { if (!open) close(); }}>
      <Modal.Container size="lg" scroll="inside"><Modal.Dialog className="media-dialog">
        <MediaAria />
        <Modal.Header>
          <Modal.Heading>导入模板文件夹</Modal.Heading>
          <p>只识别“分类 / 模板N”内的直接视频，分类根目录的散落素材会被忽略。</p>
        </Modal.Header>
        <Modal.Body className="media-stack">
          <div className="media-stack">
            <Label htmlFor="template-folder-files">模板文件夹</Label>
            <input ref={(node) => {
              input.current = node;
              node?.setAttribute('webkitdirectory', '');
            }} hidden id="template-folder-files" name="templateFolder" type="file" multiple accept={videoTypes}
              disabled={locked} onChange={(event) => {
                chooseFiles(Array.from(event.currentTarget.files ?? []));
                event.currentTarget.value = '';
              }} />
            <Button variant="secondary" className="self-start" isDisabled={locked} onPress={() => input.current?.click()}>
              {groups.length ? '重新选择文件夹' : '选择模板文件夹'}
            </Button>
          </div>
          {groups.length > 0 && <p role="status">已识别 {groups.length} 个模板、{total} 段视频；忽略 {ignored} 个文件。</p>}
          {!groups.length && ignored > 0 && <p role="status">没有可导入的模板视频，已忽略 {ignored} 个文件。</p>}
          {oversize.length > 0 && <p role="status">超过 200 MiB 而未导入：{oversize.join('、')}</p>}
          {invalid && <ActionError message="每个模板需包含 1–200 段视频，且包名称不能超过 80 个字符。" />}
          {groups.map((group) => <section key={group.key} className="rh-editor-panel" aria-label={group.packName}>
            <div className="media-list-toolbar">
              <h3>{group.packName} · {group.files.length} 段{group.packId && ' · 已建包'}</h3>
              {!action.pending && !group.packId && <Button size="sm" variant="ghost" onPress={() => removeGroup(group.key)}>移除模板</Button>}
            </div>
            <ol className="rh-editor-list" aria-label={group.packName + ' 片段'}>{group.files.map((item, index) =>
              <li key={item.id} className="rh-editor-row">
                <span className="min-w-0 grow break-words"><span className="rh-step mr-2">{String(index + 1).padStart(2, '0')}</span>
                  {item.file.name}{item.readyId && ' · 已入库'}</span>
                {!action.pending && !group.packId && <div className="flex flex-wrap gap-1">
                  <Button size="sm" variant="ghost" isDisabled={index === 0} aria-label={'上移 ' + item.file.name}
                    onPress={() => move(group.key, index, -1)}>上移</Button>
                  <Button size="sm" variant="ghost" isDisabled={index === group.files.length - 1}
                    aria-label={'下移 ' + item.file.name} onPress={() => move(group.key, index, 1)}>下移</Button>
                  {!item.readyId && <Button size="sm" variant="ghost" aria-label={'移除 ' + item.file.name} onPress={() => {
                    setFailureContext('');
                    action.clearError();
                    setGroups((current) => current.map((entry) => entry.key === group.key
                      ? { ...entry, files: entry.files.filter((clip) => clip.id !== item.id) } : entry)
                      .filter((entry) => entry.files.length));
                  }}>移除</Button>}
                </div>}
              </li>)}
            </ol>
          </section>)}
          {failureContext && <p role="status">失败位置：{failureContext}</p>}
          <ActionError message={action.error} />
          {stopped && !finished && <p role="status">已停止导入。已入库和已建包结果已保留，可继续导入。</p>}
          {readyCount > 0 && !finished && <p role="status">已入库 {readyCount} 段，已创建 {completed} 个模板。重试会保留这些结果。</p>}
          {finished && <p role="status">已完成 {completed} 个模板。</p>}
        </Modal.Body>
        <Modal.Footer className="media-pack-footer">
          <span role="status">已创建 {completed} / {groups.length} 个模板</span>
          <div className="media-actions">
            {action.pending && <Button variant="danger" onPress={() => {
              cancelled.current = true;
              transfer.current?.abort();
              setTransferStatus('正在停止导入…');
            }}>停止导入</Button>}
            <Button variant="secondary" isDisabled={action.pending} onPress={close}>{finished ? '完成' : '取消'}</Button>
            {!finished && <Button isDisabled={action.pending || invalid || !groups.length || !total} isPending={action.pending} onPress={run}>
              {started ? '继续导入' : '开始导入'}
            </Button>}
          </div>
        </Modal.Footer>
      </Modal.Dialog></Modal.Container>
    </Modal.Backdrop>
    <DiscardDialog open={discard} description="未完成的导入选择会清除。已入库的视频和已创建的素材包仍会保留。"
      onKeep={() => setDiscard(false)} onDiscard={() => onClose(readyCount > 0 || completed > 0)} />
  </>;
}
