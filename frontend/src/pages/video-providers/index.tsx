import { Button, Card, Checkbox, Chip, Input, Label, ListBox, Select, TextField } from '@heroui/react';
import { useEffect, useState, type FormEvent } from 'react';
import PageIntro from '../../shared/PageIntro';
import { ReadToast } from '../../shared/read-toast';
import { ApiError, requestJson } from '../../shared/api/client';
import type { PageProps } from '../../shared/contracts';
import { useOperationToast } from '../../shared/operation-toast';

const API = '/v2/video-generation/providers';

interface CredentialInfo {
  source: string;
  configured: boolean | null;
  secretName: string | null;
  fingerprint: string | null;
  updatedAt: string | null;
  retired: boolean;
}

interface ProviderRow {
  id: string;
  provider: string;
  config: Record<string, unknown>;
  concurrency: number;
  priority: number;
  enabled: boolean;
  credential: CredentialInfo;
  workflowBindings: string[];
  defaultWorkflows: string[];
}

interface FormState {
  id: string;
  provider: string;
  config: Record<string, unknown>;
  baseUrl: string;
  areaName: string;
  skuName: string;
  gpuModel: string;
  imageId: string;
  imageType: string;
  sshHostKeySha256: string;
  sshKnownHosts: string;
  concurrency: string;
  priority: string;
  enabled: boolean;
}

const PROVIDER_NAMES: Record<string, string> = {
  aigate: '智算云扉',
  runninghub: 'RunningHub（历史兼容）',
};

function isRecord(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === 'object' && !Array.isArray(value);
}

function text(value: unknown): string {
  return typeof value === 'string' ? value : '';
}

function providerName(provider: string): string {
  return PROVIDER_NAMES[provider] ?? provider;
}

function decodeCredential(value: unknown): CredentialInfo {
  const row = isRecord(value) ? value : {};
  return {
    source: text(row.source) || 'none',
    configured: typeof row.configured === 'boolean' ? row.configured : null,
    secretName: typeof row.secretName === 'string' ? row.secretName : null,
    fingerprint: typeof row.fingerprint === 'string' ? row.fingerprint : null,
    updatedAt: typeof row.updatedAt === 'string' ? row.updatedAt : null,
    retired: row.retired === true,
  };
}

function decodeProviderRow(value: unknown): ProviderRow {
  if (!isRecord(value) || !text(value.id)) throw new Error('供应商响应格式不正确');
  const config = isRecord(value.config) ? value.config : {};
  return {
    id: text(value.id),
    provider: text(value.provider),
    config,
    concurrency: typeof value.concurrency === 'number' ? value.concurrency : 1,
    priority: typeof value.priority === 'number' ? value.priority : 100,
    enabled: value.enabled === true,
    credential: decodeCredential(value.credential),
    workflowBindings: isRecord(value.workflowBindings) ? Object.keys(value.workflowBindings) : [],
    defaultWorkflows: Array.isArray(value.defaultWorkflows)
      ? value.defaultWorkflows.filter((item): item is string => typeof item === 'string')
      : [],
  };
}

function decodeProviderList(value: unknown): ProviderRow[] {
  if (!isRecord(value) || !Array.isArray(value.items)) throw new Error('供应商响应格式不正确');
  return value.items.map(decodeProviderRow);
}

function configText(config: Record<string, unknown>, key: string): string {
  const value = config[key];
  return typeof value === 'string' || typeof value === 'number' ? String(value) : '';
}

function formFromRow(row: ProviderRow): FormState {
  const { config } = row;
  return {
    id: row.id,
    provider: row.provider,
    config,
    baseUrl: configText(config, 'baseUrl'),
    areaName: configText(config, 'areaName'),
    skuName: configText(config, 'skuName'),
    gpuModel: configText(config, 'gpuModel'),
    imageId: configText(config, 'imageId'),
    imageType: configText(config, 'imageType'),
    sshHostKeySha256: configText(config, 'sshHostKeySha256'),
    sshKnownHosts: configText(config, 'sshKnownHosts'),
    concurrency: String(row.concurrency),
    priority: String(row.priority),
    enabled: row.enabled,
  };
}

function emptyForm(): FormState {
  return {
    id: '', provider: 'aigate', config: {}, baseUrl: '', areaName: '',
    skuName: '', gpuModel: '', imageId: '', imageType: '',
    sshHostKeySha256: '', sshKnownHosts: '', concurrency: '1',
    priority: '100', enabled: false,
  };
}

function credentialSummary(credential: CredentialInfo | undefined): string {
  if (!credential) return '新建配置保存 API Key 后会加密存入运行配置凭证；留空则先保存为未配置。';
  if (credential.source === 'config_center') {
    if (credential.retired) return `配置中心凭证 ${credential.secretName ?? ''} 已归档，填写新的 API Key 保存后改为新凭证。`;
    if (credential.configured) {
      const details = [credential.secretName, credential.fingerprint ? `指纹 ${credential.fingerprint}` : null]
        .filter(Boolean).join(' · ');
      return `已由配置中心凭证管理保存（${details}）。明文不回读。`;
    }
    return `配置中心凭证尚未写入（${credential.secretName ?? '待创建'}）。填写 API Key 并保存即可加密写入。`;
  }
  if (credential.source === 'env') {
    return `当前沿用服务端环境变量 ${credential.secretName ?? ''}（旧方式）。填写新的 API Key 保存后会改存配置中心凭证。`;
  }
  if (credential.source === 'integration') return '当前沿用历史 integration 凭据引用。填写新的 API Key 保存后会改存配置中心凭证。';
  return '尚未配置 API Key。';
}

function saveError(error: unknown): string {
  if (error instanceof ApiError) {
    if (error.status === 403) return '当前账号没有供应商配置的写权限';
    if (error.status === 409 && error.detail === 'CREDENTIAL_SECRET_RETIRED') return '凭证名已被归档，请先在运行配置恢复该凭证';
    if (error.status === 422) return '请检查配置 ID、并发、优先级、镜像类型和凭证参数';
  }
  return '未确认操作结果，请刷新核对';
}

export default function VideoProviders({ bootstrap }: PageProps) {
  const root = bootstrap.rootPath;
  const canWrite = bootstrap.roleCapabilities?.readwrite === true;
  const notify = useOperationToast();
  const [rows, setRows] = useState<ProviderRow[]>();
  const [loading, setLoading] = useState(true);
  const [readError, setReadError] = useState<string>();
  const [revision, setRevision] = useState(0);
  const [selected, setSelected] = useState<string>('new');
  const [form, setForm] = useState<FormState>(emptyForm);
  const [apiKey, setApiKey] = useState('');
  const [busy, setBusy] = useState(false);

  // biome-ignore lint/correctness/useExhaustiveDependencies: revision 是刷新计数，变化时需要重新读取供应商配置，函数体内不引用它
  useEffect(() => {
    const controller = new AbortController();
    setLoading(true);
    setReadError(undefined);
    requestJson<unknown>(root, API, { signal: controller.signal })
      .then(({ data }) => {
        if (controller.signal.aborted) return;
        const items = decodeProviderList(data);
        setRows(items);
        setSelected((current) => (current === 'new' && !items.some((item) => item.id === 'new')
          ? (items[0]?.id ?? 'new') : current));
      })
      .catch(() => {
        if (!controller.signal.aborted) setReadError('无法读取供应商配置');
      })
      .finally(() => { if (!controller.signal.aborted) setLoading(false); });
    return () => controller.abort();
  }, [root, revision]);

  const selectedRow = selected !== 'new' ? rows?.find((row) => row.id === selected) : undefined;

  useEffect(() => {
    if (selected === 'new') { setForm(emptyForm()); setApiKey(''); return; }
    const row = rows?.find((item) => item.id === selected);
    if (row) { setForm(formFromRow(row)); setApiKey(''); }
  }, [selected, rows]);

  function setField<K extends keyof FormState>(key: K, value: FormState[K]) {
    setForm((current) => ({ ...current, [key]: value }));
  }

  function selectRow(id: string) {
    setSelected(id);
    setApiKey('');
  }

  async function save(event?: FormEvent) {
    event?.preventDefault();
    if (busy || !canWrite) return;
    const id = selected === 'new' ? form.id.trim() : form.id;
    if (!id || id.length > 100) { notify.warning('配置 ID 不能为空或超过 100 个字符'); return; }
    const concurrency = Number(form.concurrency);
    if (!Number.isInteger(concurrency) || concurrency < 1 || concurrency > 8) {
      notify.warning('全局并发必须是 1–8 的整数'); return;
    }
    const priority = Number(form.priority);
    if (!Number.isInteger(priority) || priority < 0 || priority > 100000) {
      notify.warning('优先级必须是 0–100000 的整数'); return;
    }
    const imageType = form.imageType.trim();
    if (imageType && !['1', '2', '3', '4'].includes(imageType)) {
      notify.warning('镜像类型只能是 1–4'); return;
    }
    const config: Record<string, unknown> = { ...form.config };
    const setOrDelete = (key: string, value: string) => {
      const trimmed = value.trim();
      if (trimmed) config[key] = trimmed; else delete config[key];
    };
    setOrDelete('baseUrl', form.baseUrl);
    setOrDelete('areaName', form.areaName);
    setOrDelete('skuName', form.skuName);
    setOrDelete('gpuModel', form.gpuModel);
    setOrDelete('imageId', form.imageId);
    setOrDelete('imageType', imageType);
    setOrDelete('sshHostKeySha256', form.sshHostKeySha256);
    setOrDelete('sshKnownHosts', form.sshKnownHosts);
    const body: Record<string, unknown> = {
      provider: form.provider,
      config,
      concurrency,
      priority,
      enabled: form.enabled,
    };
    const key = apiKey.trim();
    if (key) body.apiKey = key;
    setBusy(true);
    try {
      const { data } = await requestJson<unknown>(root, `${API}/${encodeURIComponent(id)}`, {
        method: 'PUT', body: JSON.stringify(body),
      });
      const saved = decodeProviderRow(data);
      setRows((current) => {
        const rest = (current ?? []).filter((item) => item.id !== saved.id);
        return [...rest, saved].sort((left, right) => left.priority - right.priority || left.id.localeCompare(right.id));
      });
      setSelected(saved.id);
      setApiKey('');
      notify.success('供应商配置已保存', key ? 'API Key 已加密保存到运行配置凭证' : undefined);
    } catch (error) {
      notify.failure('保存供应商配置失败', saveError(error), { uncertain: !(error instanceof ApiError) });
    } finally {
      setBusy(false);
    }
  }

  return <div className="erp-page">
    <ReadToast loading={loading} title="正在读取供应商配置" error={readError} retry={() => setRevision((value) => value + 1)} />
    <PageIntro eyebrow="换装视频" title="供应商管理" description="配置智算云扉等供应商的请求接口、API Key 与实例参数；API Key 加密保存到运行配置凭证，页面只显示凭证名和指纹。">
      <Button variant="secondary" isDisabled={loading} onPress={() => setRevision((value) => value + 1)}>刷新</Button>
    </PageIntro>
    {!canWrite && <p className="text-sm text-muted">当前账号只读，可查看但不能修改供应商配置。</p>}
    <div className="grid items-start gap-5 xl:grid-cols-[minmax(0,340px)_minmax(0,1fr)]">
      <Card className="min-w-0 p-5">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h3 className="text-lg font-semibold">供应商列表</h3>
          <Button size="sm" variant="secondary" isDisabled={!canWrite || busy} onPress={() => selectRow('new')}>新建供应商</Button>
        </div>
        {rows && rows.length === 0 && <p className="mt-3 text-sm text-muted">暂无供应商配置。</p>}
        <ul className="mt-3 divide-y divide-separator">
          {rows?.map((row) => <li key={row.id}>
            <button type="button" aria-pressed={selected === row.id} onClick={() => selectRow(row.id)}
              className="w-full space-y-1 py-3 text-left">
              <span className="flex flex-wrap items-center justify-between gap-2">
                <strong className="break-all">{row.id}</strong>
                <Chip size="sm">{row.enabled ? '已启用' : '已停用'}</Chip>
              </span>
              <span className="block text-sm text-muted">{providerName(row.provider)} · {configText(row.config, 'baseUrl') || '默认接口'}</span>
              <span className="block text-sm text-muted">{credentialSummary(row.credential).split('。')[0]}</span>
              <span className="block text-sm text-muted">绑定工作流：{row.workflowBindings.length ? row.workflowBindings.join('、') : '尚未绑定'}</span>
            </button>
          </li>)}
        </ul>
      </Card>
      <Card className="min-w-0 p-5">
        {selected === 'new' || selectedRow
          ? <form aria-label="供应商配置" className="space-y-5" onSubmit={(event) => { void save(event); }}>
              <div className="flex flex-wrap items-center justify-between gap-3">
                <h3 className="text-lg font-semibold">{selected === 'new' ? '新建供应商配置' : `编辑 ${form.id}`}</h3>
                <Button type="submit" isDisabled={!canWrite || busy}>{busy ? '保存中…' : '保存配置'}</Button>
              </div>
              <div className="grid gap-4 md:grid-cols-2">
                <TextField value={form.id} isRequired isDisabled={selected !== 'new' || busy}
                  onChange={(value) => setField('id', value)}>
                  <Label>配置 ID</Label>
                  <Input placeholder="例如 aigate-east1" maxLength={100} autoComplete="off" />
                </TextField>
                <Select className="min-w-0" aria-label="供应商" value={`provider:${form.provider}`}
                  isDisabled={selected !== 'new' || busy}
                  onChange={(key) => {
                    if (typeof key === 'string' && key.startsWith('provider:')) setField('provider', key.slice(9));
                  }}>
                  <Label>供应商</Label>
                  <Select.Trigger className="h-11 w-full"><Select.Value /><Select.Indicator /></Select.Trigger>
                  <Select.Popover><ListBox>
                    <ListBox.Item id="provider:aigate" textValue="智算云扉">智算云扉</ListBox.Item>
                    <ListBox.Item id="provider:runninghub" textValue="RunningHub（历史兼容）">RunningHub（历史兼容）</ListBox.Item>
                    {!['aigate', 'runninghub'].includes(form.provider) && form.provider && <ListBox.Item
                      id={`provider:${form.provider}`} textValue={form.provider}>{form.provider}</ListBox.Item>}
                  </ListBox></Select.Popover>
                </Select>
                <TextField value={form.concurrency} isDisabled={busy}
                  onChange={(value) => setField('concurrency', value)}>
                  <Label>全局并发（1–8）</Label>
                  <Input type="number" min={1} max={8} step={1} />
                </TextField>
                <TextField value={form.priority} isDisabled={busy}
                  onChange={(value) => setField('priority', value)}>
                  <Label>优先级（0–100000）</Label>
                  <Input type="number" min={0} max={100000} step={1} />
                </TextField>
              </div>
              <div className="flex items-center gap-2">
                <Checkbox slot={null} aria-label="启用此供应商配置" isSelected={form.enabled}
                  isDisabled={!canWrite || busy} onChange={(value) => setField('enabled', value)}>
                  <Checkbox.Content><Checkbox.Control><Checkbox.Indicator /></Checkbox.Control></Checkbox.Content>
                </Checkbox>
                <span>启用此供应商配置</span>
              </div>
              <section className="space-y-4" aria-label="请求接口与实例参数">
                <div>
                  <h4 className="font-semibold">请求接口与实例参数</h4>
                  <p className="text-sm text-muted">请求接口、区域、镜像与 SSH 参数由智算云扉（AIGate）运行链路读取；留空使用服务端默认值。</p>
                </div>
                <div className="grid gap-4 md:grid-cols-2">
                  <TextField value={form.baseUrl} isDisabled={busy} onChange={(value) => setField('baseUrl', value)}>
                    <Label>请求接口 baseUrl</Label>
                    <Input placeholder={form.provider === 'runninghub' ? 'https://www.runninghub.cn' : 'https://waas.aigate.cc'} maxLength={500} autoComplete="off" />
                  </TextField>
                  <TextField value={form.areaName} isDisabled={busy} onChange={(value) => setField('areaName', value)}>
                    <Label>区域 areaName</Label>
                    <Input placeholder="例如 华东一区" maxLength={100} autoComplete="off" />
                  </TextField>
                  <TextField value={form.skuName} isDisabled={busy} onChange={(value) => setField('skuName', value)}>
                    <Label>SKU 名称 skuName（与 GPU 型号二选一）</Label>
                    <Input placeholder="例如 5090-32GB" maxLength={150} autoComplete="off" />
                  </TextField>
                  <TextField value={form.gpuModel} isDisabled={busy} onChange={(value) => setField('gpuModel', value)}>
                    <Label>GPU 型号 gpuModel</Label>
                    <Input placeholder="例如 RTX 5090" maxLength={150} autoComplete="off" />
                  </TextField>
                  <TextField value={form.imageId} isDisabled={busy} onChange={(value) => setField('imageId', value)}>
                    <Label>私有镜像 ID</Label>
                    <Input placeholder="镜像 ID" maxLength={100} autoComplete="off" />
                  </TextField>
                  <TextField value={form.imageType} isDisabled={busy} onChange={(value) => setField('imageType', value)}>
                    <Label>镜像类型 imageType（1–4）</Label>
                    <Input maxLength={1} autoComplete="off" />
                  </TextField>
                  <TextField value={form.sshHostKeySha256} isDisabled={busy} onChange={(value) => setField('sshHostKeySha256', value)}>
                    <Label>SSH Host Key SHA256</Label>
                    <Input placeholder="SHA256:..." maxLength={200} autoComplete="off" />
                  </TextField>
                  <TextField value={form.sshKnownHosts} isDisabled={busy} onChange={(value) => setField('sshKnownHosts', value)}>
                    <Label>SSH known_hosts 路径</Label>
                    <Input placeholder="可选" maxLength={500} autoComplete="off" />
                  </TextField>
                </div>
              </section>
              <section className="space-y-3 rounded-xl border border-default p-4" aria-label="API Key">
                <div>
                  <h4 className="font-semibold">API Key</h4>
                  <p className="text-sm text-muted">{credentialSummary(selectedRow?.credential)}</p>
                </div>
                <TextField value={apiKey} isDisabled={!canWrite || busy} onChange={setApiKey}>
                  <Label>填写新的 API Key（留空表示不修改）</Label>
                  <Input type="password" autoComplete="new-password" maxLength={16384} placeholder="保存后加密存入运行配置凭证" />
                </TextField>
                <p className="text-sm text-muted">API Key 写入「运行配置 → 业务配置 → 凭证管理」，这里只显示凭证名、指纹和状态，不回读明文。</p>
              </section>
            </form>
          : <p className="text-sm text-muted">请选择左侧供应商，或点击「新建供应商」。</p>}
      </Card>
    </div>
  </div>;
}
