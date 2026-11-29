// Fixed, private stdio worker. No caller-provided JS, shell, URL, or CLI arguments.
import { spawnSync } from 'node:child_process';
import { createInterface } from 'node:readline';

const lines = createInterface({ input: process.stdin, crlfDelay: Infinity })[Symbol.asyncIterator]();
const read = async () => JSON.parse((await lines.next()).value);
const emit = value => process.stdout.write(JSON.stringify(value) + '\n');
const request = await read();
const { operation, input, config } = request;
const accepted = new Set(['scan_link_candidates', 'link_one', 'verify_link', 'audit_batch']);
if (!accepted.has(operation)) throw new Error('OPERATION_UNSUPPORTED');
const binding = config.stores?.[String(input.shopPk)];
if (!binding?.storeId || !binding?.expectedName || !config.ziniaoExecutable) throw new Error('STORE_NOT_CONFIGURED');
const bundle = 'https://lf-gs-frontend-cn.fanchenstatic.com/obj/she-op-static/i18n/ecom/business/creation-atlas/ads/js/entry-esm.j28t9i1h.js';

function cli(args) {
  const result = spawnSync(config.ziniaoExecutable, args, {
    shell: false, encoding: 'utf8', timeout: 100000, maxBuffer: 8 * 1024 * 1024,
    windowsHide: true,
  });
  if (result.error || result.status !== 0) throw new Error('ZINIAO_RESULT_UNKNOWN');
  const value = JSON.parse(result.stdout);
  if (value.ok !== true) throw new Error('ZINIAO_REJECTED');
  return value;
}

async function step(stepId, action) {
  emit({ type: 'step', stepId });
  const permission = await read();
  if (permission.allow !== true || permission.stepId !== stepId) throw new Error('STEP_PERMISSION_INVALID');
  const result = await action();
  emit({ type: 'step_result', stepId, result });
  if ((await read()).continue !== true) throw new Error('STOP_AT_CHECKPOINT');
  return result;
}

// This function's source is fixed in the installed worker. Only JSON data is embedded.
async function platform(command, data, moduleUrl) {
  try {
    const mod = await import(moduleUrl);
    if (typeof mod.hc !== 'function' || typeof mod.tl !== 'function' || typeof mod.h5 !== 'function') {
      return JSON.stringify({ error: 'ADAPTER_INCOMPATIBLE' });
    }
    if (command === 'create_once') {
      if (typeof mod.h9 !== 'function') return JSON.stringify({ error: 'ADAPTER_INCOMPATIBLE' });
      // Deliberately no retry and no verification in this write invocation.
      await mod.h9({ custom_anchor_list: [{ item_id: data.itemId, spu_id: data.productId, identity: data.identity }] });
      return JSON.stringify({ createReturned: true, platformVideoId: data.itemId });
    }
    const identities = [];
    const raw = await mod.tl({});
    for (const values of Object.values(raw || {})) {
      if (!Array.isArray(values)) continue;
      for (const value of values) {
        const identity = mod.h5(value);
        if (identity && Object.keys(identity).length) identities.push(identity);
      }
    }
    if (!identities.length) return JSON.stringify({ error: 'IDENTITIES_UNAVAILABLE' });
    const query = {
      spu_id_list: [], identity_list: identities, need_auth_code_video: false,
      sort_field: 6, sort_order: 2, offset: 0, count: 200,
      include_non_anchor_video: true, include_multi_anchor_video: true,
      spu_id_blocklist: [], allow_other_shop_spu_video: true, skip_spu_valid_check: true,
      flatten_multi_anchor: false, need_can_change_anchor: true, need_no_anchor_in_req_shop: false,
      need_custom_anchor: true, need_product_info: true, need_block_custom_anchor_spu: false,
      search_condition: { item_id_list: [], exclude_item_id_list: [] },
    };
    const rows = new Map();
    let complete = false;
    let pageCount = 0;
    for (let page = 0; page < 50; page++) {
      query.offset = page * 200;
      const result = await mod.hc(query);
      if (!result || !Array.isArray(result.item_list)) throw new Error('POOL_SHAPE_INVALID');
      const values = result.item_list;
      pageCount++;
      for (const value of values) rows.set(String(value.item_id), {
        platformVideoId: String(value.item_id), caption: String(value.text || ''),
        linkedProductIds: (value.spu_infos || []).map(v => String(v.spu_id)),
        username: value.identity_info?.username || '',
        platformAccountId: String(value.identity_info?.tt_uid || ''),
        createdAt: value.create_time, vid: value.video_info?.vid || '',
        identity: mod.h5(value.identity_info),
      });
      const total = result.pagination?.total;
      if (values.length < 200) {
        complete = Number.isInteger(total) && rows.size >= total;
        break;
      }
    }
    return JSON.stringify({ rows: [...rows.values()], scanComplete: complete, pageCount,
      observedAt: new Date().toISOString(), adapterVersion: 'creation-atlas-j28t9i1h' });
  } catch (error) {
    return JSON.stringify({ error: error?.message === 'POOL_SHAPE_INVALID' ? 'POOL_SHAPE_INVALID' : 'PLATFORM_RESULT_UNKNOWN' });
  }
}

function page(command, payload = {}) {
  const listing = cli(['page', 'list', '--store-id', String(binding.storeId)]);
  const pages = listing.data?.data?.pages || [];
  const target = pages.find(p => /\/ads-creation\//.test(p.url || ''));
  if (!target?.targetId) throw new Error('STORE_PAGE_NOT_READY');
  const src = `(${platform.toString()})(${JSON.stringify(command)},${JSON.stringify(payload)},${JSON.stringify(bundle)})`;
  const response = cli(['page', 'exec', '--store-id', String(binding.storeId),
    '--target-id', String(target.targetId), '--script', src, '--timeout', '60000', '--request-timeout', '90s']);
  const encoded = response.data?.data?.result;
  if (typeof encoded !== 'string') throw new Error('PAGE_RESPONSE_INVALID');
  const result = JSON.parse(encoded);
  if (result.error) throw new Error(result.error);
  return result;
}

function matched(scan) {
  const row = scan.rows.find(r => r.platformVideoId === input.platformVideoId);
  if (!row || !input.accountName || row.username.toLowerCase() !== input.accountName.replace(/^@/, '').toLowerCase()) {
    throw new Error('PLATFORM_IDENTITY_UNCONFIRMED');
  }
  if (input.platformAccountId && row.platformAccountId !== input.platformAccountId) throw new Error('PLATFORM_ACCOUNT_MISMATCH');
  return row;
}

const facts = Object.fromEntries(['accountId', 'deviceSerial', 'productId', 'platformVideoId'].filter(k => input[k] !== undefined).map(k => [k, input[k]]));
let result;
if (operation === 'scan_link_candidates' || operation === 'audit_batch') {
  const scan = await step('read', () => page('read'));
  // A scan is evidence; the server, not this worker, resolves candidates/batch coverage.
  result = { outcome: scan.scanComplete ? 'candidates_observed' : 'unknown', reasonCode: scan.scanComplete ? 'SERVER_RECONCILIATION_REQUIRED' : 'SCAN_INCOMPLETE', facts: { ...facts, ...scan } };
  if (operation === 'audit_batch' && Array.isArray(input.expectedLinks) && input.expectedLinks.length) {
    const verifiedVideoTaskIds = input.expectedLinks.filter(expected => {
      const row = scan.rows.find(r => r.platformVideoId === expected.platformVideoId);
      return row && expected.accountName && row.username.toLowerCase() === expected.accountName.replace(/^@/, '').toLowerCase()
        && row.linkedProductIds.length === 1 && row.linkedProductIds[0] === expected.productId;
    }).map(expected => expected.videoTaskId);
    result = { outcome: scan.scanComplete && verifiedVideoTaskIds.length === input.expectedLinks.length ? 'audit_passed' : 'unknown',
      facts: { ...facts, scanComplete: scan.scanComplete, verifiedVideoTaskIds, observedAt: scan.observedAt } };
  }
} else {
  const first = await step(operation === 'link_one' ? 'read' : 'verify', () => page('read'));
  const row = matched(first);
  if (operation === 'link_one' && row.linkedProductIds.length === 0) {
    if (!row.identity || !Object.keys(row.identity).length) throw new Error('IDENTITY_UNAVAILABLE');
    await step('create_once', () => page('create_once', { itemId: row.platformVideoId, productId: input.productId, identity: row.identity }));
    const verified = await step('verify', () => page('read'));
    const current = matched(verified);
    const correct = current.linkedProductIds.length === 1 && current.linkedProductIds[0] === input.productId;
    result = { outcome: correct ? 'linked_verified' : 'unknown', facts: { ...facts, linkedProductIds: current.linkedProductIds, scanComplete: verified.scanComplete, observedAt: verified.observedAt } };
  } else {
    const correct = row.linkedProductIds.length === 1 && row.linkedProductIds[0] === input.productId;
    result = { outcome: correct ? 'linked_verified' : 'blocked', reasonCode: correct ? null : 'ANCHOR_CONFLICT', facts: { ...facts, linkedProductIds: row.linkedProductIds, scanComplete: first.scanComplete, observedAt: first.observedAt } };
  }
}
emit({ type: 'done', result });
process.exitCode = 0;
await lines.return();
