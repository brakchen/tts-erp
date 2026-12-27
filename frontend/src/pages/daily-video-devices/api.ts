import { requestJson } from '../../shared/api/client';

export interface Host {
  agentId: string; displayName: string; os: string; agentVersion: string; status: string;
  hostOnline: boolean; gatewayOnline: boolean; scan: string; lastHeartbeatAt: string | null;
  onlineCount: number; configState: string; appliedVersion: number; targetVersion: number;
}
export interface Phone {
  deviceSerial: string; shopPk: number; routeGeneration: number; bindingVersion: number;
  routeState: string; canReapprove?: boolean; adbState: string; present: boolean; remoteAllowed: boolean;
}
export type ShopGrantCandidate = Pick<Phone, 'deviceSerial' | 'shopPk' | 'bindingVersion'>;
export interface Detail extends Host {
  devices: Phone[]; shopPks: number[]; sourceKey?: string; assignmentVersion: number;
  shopGrantCandidates?: ShopGrantCandidate[];
  lastAckAt: string | null; lastAppliedAt: string | null; reasonCode: string | null;
  templates: { sourceKey: string; sourceVersion: number }[];
}
export interface Hosts { items: Host[]; total: number }
export interface Ticket { code: string; expiresAt: string }

export async function agents<T>(root: string, path: string, method = 'GET', body?: object) {
  const { data } = await requestJson<T>(root, '/v2/device-agents' + path, {
    method, signal: AbortSignal.timeout(15000),
    body: body && JSON.stringify({ ...body, requestId: crypto.randomUUID() }),
  });
  return data;
}

export function validShopGrantCandidates(items: ShopGrantCandidate[] | undefined) {
  return items === undefined || (Array.isArray(items) && items.every(item =>
    typeof item?.deviceSerial === 'string' && /^[A-Za-z0-9]{4,64}$/.test(item.deviceSerial)
    && Number.isSafeInteger(item.shopPk) && item.shopPk > 0
    && Number.isSafeInteger(item.bindingVersion) && item.bindingVersion > 0));
}

export async function grantShop(root: string, agentId: string, phone: ShopGrantCandidate) {
  const path = '/' + encodeURIComponent(agentId) + '/shop-grants/' + encodeURIComponent(phone.deviceSerial);
  const result = await agents<ShopGrantCandidate & { agentId: string; added: boolean }>(root, path, 'PUT', {
    expectedShopPk: phone.shopPk, expectedBindingVersion: phone.bindingVersion,
  });
  if (result?.agentId !== agentId || result.deviceSerial !== phone.deviceSerial || result.shopPk !== phone.shopPk
    || result.bindingVersion !== phone.bindingVersion || typeof result.added !== 'boolean') {
    throw new Error('店铺授权回执不匹配');
  }
}
