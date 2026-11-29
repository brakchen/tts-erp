// Fixed platform functions; imported by the worker and exercised with fake modules.
export function verifyStoreBinding(listing, binding) {
  if (!Array.isArray(listing.data?.items)) throw new Error('STORE_LIST_SHAPE_INVALID');
  const matches = listing.data.items.filter(item => String(item.storeId) === String(binding.storeId));
  if (matches.length !== 1 || matches[0].storeName !== binding.expectedName
      || !String(matches[0].platformName || '').toLowerCase().includes('tiktok')) {
    throw new Error('STORE_IDENTITY_MISMATCH');
  }
  return { storeId: String(matches[0].storeId), storeName: matches[0].storeName,
    platformName: matches[0].platformName, observedAt: new Date().toISOString() };
}

export async function platform(command, data, moduleUrl) {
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
    let maximumTotal = null;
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
      const rawTotal = result.pagination?.total;
      const total = typeof rawTotal === 'string' && /^\d+$/.test(rawTotal) ? Number(rawTotal) : rawTotal;
      if (Number.isSafeInteger(total) && total >= 0) maximumTotal = Math.max(maximumTotal ?? 0, total);
      if (values.length < 200) {
        complete = Number.isSafeInteger(total) && total >= 0 && maximumTotal !== null && rows.size >= maximumTotal;
        break;
      }
    }
    return JSON.stringify({ rows: [...rows.values()], scanComplete: complete, pageCount, reportedTotal: maximumTotal,
      observedAt: new Date().toISOString(), adapterVersion: 'creation-atlas-j28t9i1h' });
  } catch (error) {
    return JSON.stringify({ error: error?.message === 'POOL_SHAPE_INVALID' ? 'POOL_SHAPE_INVALID' : 'PLATFORM_RESULT_UNKNOWN' });
  }
}
