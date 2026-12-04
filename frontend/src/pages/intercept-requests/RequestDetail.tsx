import { Modal } from '@heroui/react';
import { useCallback } from 'react';
import { useCaptureRead } from '../intercept-stats/useCaptureRead';
import { decodeRequest, formatTime } from './contracts';

function JsonSection({ title, value }: { title: string; value: unknown }) {
  return <section><h3>{title}</h3><pre className="max-h-80 overflow-auto whitespace-pre-wrap break-all">{value == null ? '—' : JSON.stringify(value, null, 2)}</pre></section>;
}
export default function RequestDetail({ rootPath, requestId, close }: { rootPath: string; requestId: string | null; close: () => void }) {
  const decode = useCallback((value: unknown) => {
    const decoded = decodeRequest(value);
    if (decoded.request_id !== requestId) throw Error('请求详情响应格式错误');
    return decoded;
  }, [requestId]);
  const detail = useCaptureRead(rootPath, requestId === null ? null : `/v2/intercept/requests/${encodeURIComponent(requestId)}`, decode, '详情');
  const request = detail.data?.request_id === requestId ? detail.data : undefined;
  return <Modal.Backdrop isOpen={requestId !== null} onOpenChange={(open) => { if (!open) close(); }}><Modal.Container size="lg" scroll="inside"><Modal.Dialog>
    <Modal.CloseTrigger aria-label="关闭详情" /><Modal.Header><Modal.Heading>请求详情</Modal.Heading></Modal.Header>
    <Modal.Body className="space-y-4" aria-busy={detail.loading}>
      {request ? <>
        <dl className="grid grid-cols-[auto_minmax(0,1fr)] gap-3 break-all">
          <dt>请求 ID</dt><dd>{request.request_id}</dd><dt>方法</dt><dd>{request.method}</dd><dt>URL</dt><dd>{request.url ?? '—'}</dd>
          <dt>域名</dt><dd>{request.endpoint_host}</dd><dt>路径</dt><dd>{request.endpoint_path}</dd>
          <dt>白名单</dt><dd>{request.is_whitelisted ? `是 (配置 #${request.matched_config_id ?? '—'})` : '否'}</dd>
          <dt>耗时</dt><dd>{request.duration_ms == null ? '—' : `${request.duration_ms}ms`}</dd>
          <dt>状态码</dt><dd>{request.response_status ?? '—'}</dd><dt>时间</dt><dd>{formatTime(request.captured_at)}</dd>
          {request.error_type && <><dt>错误类型</dt><dd>{request.error_type}</dd></>}
          {request.error_message && <><dt>错误信息</dt><dd>{request.error_message}</dd></>}
        </dl>
        <JsonSection title="请求头" value={request.request_headers} /><JsonSection title="请求体" value={request.request_body} />
        <JsonSection title="响应头" value={request.response_headers} /><JsonSection title="响应体" value={request.response_body} />
      </> : <p>—</p>}
    </Modal.Body>
  </Modal.Dialog></Modal.Container></Modal.Backdrop>;
}
