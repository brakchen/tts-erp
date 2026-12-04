export interface InterceptRequest {
  request_id: string; method: string; endpoint_host: string; endpoint_path: string;
  captured_at: string | null; response_status: number | null; duration_ms: number | null; is_whitelisted: boolean;
  url?: string | null; matched_config_id?: number | null; error_type?: string | null; error_message?: string | null;
  request_headers?: unknown; request_body?: unknown; response_headers?: unknown; response_body?: unknown;
}
export interface RequestList { requests: InterceptRequest[]; total: number; limit: number; offset: number }
const record = (value: unknown): value is Record<string, unknown> => typeof value === 'object' && value !== null && !Array.isArray(value);
function request(value: unknown): value is InterceptRequest {
  return record(value) && ['request_id', 'method', 'endpoint_host', 'endpoint_path'].every((key) => typeof value[key] === 'string')
    && typeof value.is_whitelisted === 'boolean' && (value.response_status === null || typeof value.response_status === 'number')
    && (value.duration_ms === null || typeof value.duration_ms === 'number')
    && (value.captured_at === null || typeof value.captured_at === 'string');
}
export function decodeRequests(value: unknown): RequestList {
  if (!record(value) || !Array.isArray(value.requests) || !value.requests.every(request)
    || typeof value.total !== 'number' || !Number.isSafeInteger(value.total) || value.total < 0) throw Error('拦截记录响应格式错误');
  return value as unknown as RequestList;
}
export function decodeRequest(value: unknown): InterceptRequest {
  if (!record(value) || !request(value.request)) throw Error('请求详情响应格式错误');
  return value.request;
}
export function formatTime(value: string | null | undefined) {
  return !value || Number.isNaN(Date.parse(value)) ? '—' : new Date(value).toISOString().replace('T', ' ').replace('Z', ' UTC');
}
