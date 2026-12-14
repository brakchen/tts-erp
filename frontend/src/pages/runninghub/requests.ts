import { ApiError } from '../../shared/api/client';
import { useRealtimeRead } from '../../shared/realtime';

const messages: Record<string, string> = {
  ACTIVE_HUMAN_REQUIRED: '请选择在用的人物。',
  ACTIVE_HUMAN_TEMPLATE_REQUIRED: '所选模板或人物已不可用，请刷新后重新选择。',
  CLIPS_MUST_BELONG_TO_HUMAN: '参考视频已从该人物移除，请刷新后重新选择。',
  READY_ASSET_REQUIRED: '所选素材已不可用，请刷新后重新选择。',
  DISTINCT_VIDEO_CONTENTS_REQUIRED: '所选参考视频含重复内容，请选择不同视频。',
  BATCH_SIZE_EXCEEDED: '片段数超出单批次上限，请减少所选素材或片段。',
  FIRST_CLIP_READY_REQUIRED: '当前批次已无法续跑，请查看最新状态。',
};

export function errorText(error: unknown) {
  if (error instanceof ApiError) {
    if (error.status === 403) return '无权执行此操作。';
    if (error.status === 401) return '会话已过期，请重新登录。';
    if (error.status === 429) return '请求过于频繁，请稍后刷新。';
    if (typeof error.detail === 'string' && /^[A-Z0-9_: .-]+$/.test(error.detail)) {
      return messages[error.detail] ?? `操作未完成：${error.detail}`;
    }
  }
  return '请求未完成。请刷新查看实际状态，写操作不会自动重放。';
}

export function useRead<T>(root: string, path: string | null, revision: number, polling = false) {
  const read = useRealtimeRead<T>({
    root, path, revision, intervalMs: polling ? 10_000 : 0, identity: true, message: errorText,
  });
  return { data: read.data, error: read.error, loading: read.loading, background: read.background };
}
