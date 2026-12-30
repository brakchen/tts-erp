import { decodeUploadConfirmation, decodeUploadTicket, type UploadTicket } from './contracts';
import { ApiError } from '../../shared/api/client';
import { transferMediaFile } from '../../shared/api/file-transfer';
import { mediaWrite } from './media-ui';

export const imageTypes = 'image/jpeg,image/png,image/webp,image/gif';
export const videoTypes = 'video/mp4,video/webm,video/quicktime';
export const maximumVideoBytes = 200 * 1024 * 1024;

export interface UploadQueueItem {
  file: File;
  ticket?: UploadTicket;
  sent?: boolean;
  readyId?: string;
}

export async function uploadVideo(root: string, item: UploadQueueItem, controller: AbortController, progress: (value: number) => void) {
  if (!item.ticket || (!item.sent && Date.parse(item.ticket.uploadExpiresAt) <= Date.now())) {
    item.ticket = await requestUpload(root, item.file, item.file.name.slice(0, 255), []);
  }
  if (!item.sent) {
    await transferMediaFile(item.ticket, item.file, controller, progress);
    item.sent = true;
  }
  try {
    await confirmUpload(root, item.ticket);
  } catch (failure) {
    if (failure instanceof ApiError && failure.status === 409 &&
      (failure.detail === 'UPLOAD_NOT_FOUND' || failure.detail === 'SIZE_MISMATCH')) {
      item.ticket = undefined;
      item.sent = false;
    }
    throw failure;
  }
  item.readyId = item.ticket.assetId;
}

export function requestUpload(root: string, file: File, filename: string, tags: string[], isPortrait = false) {
  return mediaWrite(root, '/assets/upload-url', 'POST', decodeUploadTicket, {
    filename, contentType: file.type, sizeBytes: file.size, tags, ...(isPortrait && { isPortrait }),
  });
}

export function confirmUpload(root: string, ticket: UploadTicket) {
  return mediaWrite(root, '/assets/' + ticket.assetId + '/confirm', 'POST',
    (value) => decodeUploadConfirmation(value, ticket.assetId));
}

export { transferMediaFile };
