import { decodeUploadConfirmation, decodeUploadTicket, type UploadTicket } from './contracts';
import { transferMediaFile } from '../../shared/api/file-transfer';
import { mediaWrite } from './media-ui';

export const imageTypes = 'image/jpeg,image/png,image/webp,image/gif';
export const videoTypes = 'video/mp4,video/webm,video/quicktime';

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
