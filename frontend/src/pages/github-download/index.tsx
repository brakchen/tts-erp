import { useEffect, useState } from 'react';
import { Button, Card, Input, Label, TextField } from '@heroui/react';
import PageIntro from '../../shared/PageIntro';
import { ApiError, requestJson } from '../../shared/api/client';
import { pathFor } from '../../shared/api/paths';
import type { PageProps } from '../../shared/contracts';
import { useOperationToast } from '../../shared/operation-toast';

const api = '/v2/github-downloads';
type Result = {
  repository: string;
  tag: string | null;
  files: { name: string; ticket: string; size: number | null }[];
};
type Token = { id: number; expiresAt: string };

function Copy({ value, label = '复制' }: { value: string; label?: string }) {
  const notify = useOperationToast();
  return <Button size="sm" variant="secondary" onPress={async () => {
    try {
      await navigator.clipboard.writeText(value);
      notify.success('已复制');
    } catch { notify.warning('无法写入剪贴板，请手动复制'); }
  }}>{label}</Button>;
}

function Tokens({ root }: { root: string }) {
  const notify = useOperationToast();
  const [tokens, setTokens] = useState<Token[]>();
  const [created, setCreated] = useState<Token & { token: string }>();
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    const controller = new AbortController();
    requestJson<Token[]>(root, api + '/tokens', { signal: controller.signal })
      .then(({ data }) => setTokens(data))
      .catch(() => { if (!controller.signal.aborted) notify.failure('无法读取令牌，请刷新页面'); });
    return () => controller.abort();
  }, [root, notify]);

  async function update(id?: number) {
    setBusy(true);
    try {
      if (id != null) {
        await requestJson(root, api + '/tokens/' + id + '/revoke', { method: 'POST' });
        setTokens(list => list?.filter(item => item.id !== id));
        if (created?.id === id) setCreated(undefined);
        notify.success('令牌已吊销');
      } else {
        const { data } = await requestJson<Token & { token: string }>(root, api + '/tokens', { method: 'POST' });
        setCreated(data);
        setTokens(list => [{ id: data.id, expiresAt: data.expiresAt }, ...(list ?? [])]);
      }
    } catch { notify.failure('请刷新页面核对令牌状态'); }
    finally { setBusy(false); }
  }

  return <Card className="p-5">
    <div className="flex flex-wrap items-center justify-between gap-3">
      <h3 className="text-lg font-semibold">我的 Git 令牌</h3>
      <Button size="sm" variant="secondary" isDisabled={!tokens || busy || !!created} onPress={() => update()}>创建令牌</Button>
    </div>
    <p className="text-sm text-muted">首次拉取时，用户名填 git，密码填只读令牌。</p>
    {created && <div className="grid gap-2 rounded-lg bg-default p-3">
      <p>令牌仅显示一次，请立即保存。</p>
      <code className="select-all break-all">{created.token}</code>
      <div className="flex gap-2"><Copy value={created.token} label="复制令牌" />
        <Button size="sm" variant="ghost" onPress={() => setCreated(undefined)}>已保存</Button></div>
    </div>}
    <ul className="divide-y divide-separator">
      {tokens?.map(item => <li key={item.id} className="flex flex-wrap items-center justify-between gap-2 py-3 text-sm">
        <span>#{item.id} · {new Date(item.expiresAt).toLocaleDateString()} 到期</span>
        <Button size="sm" variant="ghost" isDisabled={busy} onPress={() => update(item.id)}>吊销</Button>
      </li>)}
    </ul>
  </Card>;
}

export default function GithubDownload({ bootstrap }: PageProps) {
  const root = bootstrap.rootPath;
  const notify = useOperationToast();
  const [source, setSource] = useState('');
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<Result>();
  const remote = result ? new URL(pathFor(root, '/v2/github-git/' + result.repository + '.git'), location.origin).href : '';
  async function resolve() {
    if (busy || !source.trim()) return;
    setBusy(true);
    setResult(undefined);
    const close = notify.pending('正在解析 GitHub 资源');
    try {
      const { data } = await requestJson<Result>(root, api + '/resolve', {
        method: 'POST', body: JSON.stringify({ source: source.trim() }),
      });
      setResult(data);
    } catch (error) {
      const status = error instanceof ApiError ? error.status : 0;
      notify.failure(status === 422 ? '请输入公开仓库名或 GitHub 文件链接'
        : status === 404 ? '找不到公开仓库或版本'
        : status === 429 ? '查询受限，请稍后重试或使用文件直链' : '无法解析，请稍后重试');
    } finally { close(); setBusy(false); }
  }
  return <div className="erp-page">
    <PageIntro eyebrow="GITHUB" title="下载文件或拉取代码" description="支持公开仓库、Release 附件、源码包和 Raw 文件。" />
    <div className="grid items-start gap-5 xl:grid-cols-[minmax(0,2fr)_minmax(320px,1fr)]">
      <div className="grid min-w-0 gap-5">
        <Card className="p-5">
          <form className="flex flex-wrap items-end gap-3" onSubmit={event => { event.preventDefault(); void resolve(); }}>
            <TextField className="min-w-0 flex-1 basis-64" value={source} isDisabled={busy}
              onChange={value => { setSource(value); setResult(undefined); }}>
              <Label>仓库名或 GitHub 链接</Label>
              <Input placeholder="例如 Genymobile/scrcpy" maxLength={2048} />
            </TextField>
            <Button type="submit" isDisabled={busy || !source.trim()}>解析</Button>
          </form>
        </Card>
        {result && <Card className="min-w-0 p-5">
          <h3 className="break-all text-lg font-semibold">{result.repository} {result.tag}</h3>
          <ul className="divide-y divide-separator">
            {result.files.map(file => <li key={file.ticket} className="flex items-center justify-between gap-3 py-3">
              <div className="min-w-0 break-all"><span>{file.name}</span>
                {file.size != null && <p className="text-sm text-muted">{file.size.toLocaleString()} 字节</p>}</div>
              <a className="shrink-0 text-accent underline" href={pathFor(root, api + '/files/' + file.ticket)} download>下载</a>
            </li>)}
          </ul>
        </Card>}
      </div>
      <div className="grid min-w-0 gap-5">
        {result && <Card className="min-w-0 p-5">
          <h3 className="text-lg font-semibold">Git 只读拉取</h3>
          <code className="break-all rounded-lg bg-default p-3 text-sm">git clone {remote}</code>
          <div className="flex flex-wrap gap-2"><Copy value={'git clone ' + remote} label="复制克隆命令" />
            <Copy value={'git remote add erp ' + remote} label="复制添加远端命令" /></div>
          <p className="text-sm text-muted">已有仓库添加远端后，用 git fetch erp 或 git pull --ff-only erp 分支名。</p>
        </Card>}
        <Tokens root={root} />
      </div>
    </div>
  </div>;
}
