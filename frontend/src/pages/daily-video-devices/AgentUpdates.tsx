import { Button } from '@heroui/react';
import { useState } from 'react';
import { ReadToast } from '../../shared/read-toast';
import { agents } from './api';

interface Channel {
  versions: string[];
  policy: { version: string; generation: number; state: string } | null;
  hosts: { id: string; display_name: string; agent_version: string; stage: string | null; maintenance: boolean }[];
}

export function AgentUpdates({ root }: { root: string }) {
  const [data, setData] = useState<Channel>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const latest = data?.versions[0];
  const active = data?.policy?.state === 'active' ? data.policy.version : undefined;
  async function run(state?: 'active' | 'withdrawn') {
    setBusy(true);
    setError('');
    try {
      setData(await agents<Channel>(root, '/updates', state ? 'POST' : 'GET', state ? {
        state, version: state === 'active' ? latest : active, generation: data?.policy?.generation ?? 0,
      } : undefined));
    } catch {
      setError('无法确认发布状态，请刷新并检查安装包。');
    } finally {
      setBusy(false);
    }
  }
  return <section className="space-y-3">
    <ReadToast loading={busy} title="正在同步软件版本…" />
    <Button variant="secondary" isDisabled={busy} onPress={() => data ? setData(undefined) : void run()}>
      {data ? '收起软件更新' : '软件更新'}
    </Button>
    <ReadToast title="软件更新状态不可用" error={error} />
    {data && <div className="space-y-3 rounded-xl border p-4">
      <p>{active ? '正在发布 v' + active : '暂无正在发布的版本'} · Windows x64</p>
      <p>发布后所有助手空闲时自动安装。撤回只停止尚未开始的安装。</p>
      <div className="flex flex-wrap gap-2">
        {latest && latest !== active && <Button isDisabled={busy} onPress={() => void run('active')}>发布更新 v{latest}</Button>}
        {active && <Button variant="danger" isDisabled={busy} onPress={() => void run('withdrawn')}>撤回 v{active}</Button>}
        <Button variant="secondary" isDisabled={busy} onPress={() => void run()}>刷新版本</Button>
      </div>
      {data.hosts.map(host => <p key={host.id}>{host.display_name} · v{host.agent_version} · {host.maintenance ? '维护中' : host.stage ?? '暂无更新记录'}</p>)}
    </div>}
  </section>;
}
