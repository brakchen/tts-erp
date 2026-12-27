interface DeviceControl {
  deviceSerial: string;
  /** Bridge-reported presence; absent on upsert responses. */
  online?: boolean;
  connectionHost?: string | null;
  canControl?: boolean;
  controlReason?: string | null;
  currentOperation?: string | null;
  publishAuthorized?: boolean;
  resourceState?: string;
  canForce?: boolean;
  transport?: 'legacy' | 'agent-stream-v1';
  adbState?: string | null;
  lastSeenAt?: string | null;
}

export interface DeviceBinding extends DeviceControl {
  shopPk: number;
  machineLabel: string;
  machineIndex: number;
  enabled: boolean;
  rowVersion: number;
  updatedAt: string;
}

interface UnboundDevice extends DeviceControl {
  shopPk: null;
  machineLabel: null;
  machineIndex: null;
  updatedAt: null;
  enabled: false;
  rowVersion: 0;
  publishAuthorized: false;
  transport: 'agent-stream-v1';
}

export type Device = DeviceBinding | UnboundDevice;

/** Minimal shop projection for binding options; the shops page owns the full shape. */
export interface ShopOption {
  id: number;
  shop_id: string;
  account_name: string | null;
  shop_alias: string | null;
}

const record = (value: unknown): value is Record<string, unknown> =>
  typeof value === 'object' && value !== null && !Array.isArray(value);
const positiveInt = (value: unknown): value is number =>
  typeof value === 'number' && Number.isSafeInteger(value) && value > 0;
const bad = () => new Error('设备绑定响应格式错误');

function controlFields(value: Record<string, unknown>) {
  return {
    online: value.online === true,
    connectionHost: typeof value.connectionHost === 'string' ? value.connectionHost : null,
    canControl: value.canControl === true,
    controlReason: typeof value.controlReason === 'string' ? value.controlReason : null,
    currentOperation: typeof value.currentOperation === 'string' ? value.currentOperation : null,
    publishAuthorized: value.publishAuthorized === true,
    resourceState: typeof value.resourceState === 'string' ? value.resourceState : undefined,
    canForce: value.canForce === true,
    transport: value.transport === 'agent-stream-v1' ? 'agent-stream-v1' as const : 'legacy' as const,
    adbState: typeof value.adbState === 'string' ? value.adbState : null,
    lastSeenAt: typeof value.lastSeenAt === 'string' ? value.lastSeenAt : null,
  };
}

export function decodeBinding(value: unknown): DeviceBinding {
  if (!record(value) || typeof value.deviceSerial !== 'string' || !positiveInt(value.shopPk)
      || typeof value.machineLabel !== 'string' || !positiveInt(value.machineIndex)
      || typeof value.enabled !== 'boolean'
      || !Number.isSafeInteger(value.rowVersion) || (value.rowVersion as number) < 0
      || typeof value.updatedAt !== 'string') throw bad();
  return {
    ...controlFields(value),
    deviceSerial: value.deviceSerial, shopPk: value.shopPk, machineLabel: value.machineLabel,
    machineIndex: value.machineIndex, enabled: value.enabled,
    rowVersion: value.rowVersion as number, updatedAt: value.updatedAt,
  };
}

function decodeUnbound(value: unknown): UnboundDevice {
  if (!record(value) || typeof value.deviceSerial !== 'string' || !/^[A-Za-z0-9]{4,64}$/.test(value.deviceSerial)
      || value.shopPk !== null || value.machineLabel !== null || value.machineIndex !== null
      || value.enabled !== false || value.updatedAt !== null || value.rowVersion !== 0
      || value.publishAuthorized !== false || value.transport !== 'agent-stream-v1') throw bad();
  return {
    ...controlFields(value), deviceSerial: value.deviceSerial, transport: 'agent-stream-v1',
    shopPk: null, machineLabel: null, machineIndex: null, updatedAt: null,
    enabled: false, rowVersion: 0, publishAuthorized: false,
  };
}

export function decodeBindingList(value: unknown): Device[] {
  if (!record(value) || !Array.isArray(value.items)
      || (value.unboundDevices !== undefined && !Array.isArray(value.unboundDevices))) throw bad();
  const devices = new Map<string, Device>();
  for (const entry of value.items) {
    const row = decodeBinding(entry);
    devices.set(row.deviceSerial, row);
  }
  for (const entry of value.unboundDevices ?? []) {
    const row = decodeUnbound(entry);
    if (!devices.has(row.deviceSerial)) devices.set(row.deviceSerial, row);
  }
  return [...devices.values()];
}

export function decodeShopOptions(value: unknown): ShopOption[] {
  if (!Array.isArray(value)) throw new Error('店铺响应格式错误');
  return value.map((item) => {
    if (!record(item) || !positiveInt(item.id) || typeof item.shop_id !== 'string'
        || !(item.account_name === null || typeof item.account_name === 'string')
        || !(item.shop_alias === null || typeof item.shop_alias === 'string')) {
      throw new Error('店铺响应格式错误');
    }
    return {
      id: item.id, shop_id: item.shop_id,
      account_name: item.account_name as string | null,
      shop_alias: item.shop_alias as string | null,
    };
  });
}
