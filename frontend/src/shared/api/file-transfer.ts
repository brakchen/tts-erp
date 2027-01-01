import { ApiError, retryAfterSeconds } from './client';

export interface FileUploadTicket {
  assetId: string;
  objectKey: string;
  uploadUrl: string;
  uploadExpiresAt: string;
  requiredHeaders: Record<string, string>;
}

export function transferMediaFile(ticket: FileUploadTicket, file: File, controller: AbortController, onProgress?: (value: number) => void) {
  const { signal } = controller;
  return new Promise<void>((resolve, reject) => {
    const request = new XMLHttpRequest();
    request.open('PUT', ticket.uploadUrl);
    request.withCredentials = false;
    Object.entries(ticket.requiredHeaders).forEach(([key, value]) => { request.setRequestHeader(key, value); });
    if (onProgress) request.upload.onprogress = (event) => {
      if (event.lengthComputable && event.total > 0) onProgress(Math.min(100, Math.floor(100 * event.loaded / event.total)));
    };
    const abort = () => request.abort();
    signal.addEventListener('abort', abort, { once: true });
    request.onloadend = () => signal.removeEventListener('abort', abort);
    request.onload = () => request.status >= 200 && request.status < 300 ? resolve() :
      reject(new ApiError('文件传输失败', request.status, retryAfterSeconds(request.getResponseHeader('Retry-After'))));
    request.onerror = () => reject(new Error('传输结果未确认'));
    request.onabort = () => reject(new Error('传输已中断'));
    request.send(file);
  });
}
