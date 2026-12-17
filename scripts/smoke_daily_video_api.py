#!/usr/bin/env python3
"""daily-video API 接口预验证（smoke）。

只通过 HTTP API 操作，不直连数据库。默认只做只读校验；
--write 才执行建批/授权/注册/领取等写步骤（additive，TEST_ 前缀标识）。

用法：
    set TTS_ERP_URL=https://chen.daqiangplatform.com/tts
    set TTS_ERP_EXECUTOR_TOKEN=<admin token>
    python scripts/smoke_daily_video_api.py [--write] [--business-date YYYY-MM-DD]
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
import uuid

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

RESULTS: list[tuple[str, bool, str]] = []


def step(name: str, ok: bool, detail: str) -> None:
    RESULTS.append((name, ok, detail))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}: {detail}")


def call(base: str, token: str, method: str, path: str, body: dict | None = None,
         csrf: bool = True, headers: dict | None = None) -> tuple[int, dict]:
    url = base.rstrip("/") + path
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Authorization", f"Bearer {token}")
    if body is not None:
        req.add_header("Content-Type", "application/json")
    if csrf and method != "GET":
        req.add_header("X-Requested-With", "tts-erp")
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, json.loads(resp.read().decode())
    except urllib.error.HTTPError as e:
        raw = e.read().decode()
        try:
            return e.code, json.loads(raw)
        except json.JSONDecodeError:
            return e.code, {"raw": raw[:300]}
    except urllib.error.URLError as e:
        return 0, {"error": str(e.reason)[:200]}


def code_of(body: dict) -> str:
    detail = body.get("detail")
    if isinstance(detail, dict):
        return str(detail.get("code", ""))
    return str(detail or "")[:80]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--write", action="store_true", help="enable additive write steps (batch/grant/session/claim)")
    parser.add_argument("--business-date", default="2026-12-02")
    parser.add_argument("--shop-pk", type=int, default=9007)
    args = parser.parse_args()

    base = os.environ.get("TTS_ERP_URL", "https://chen.daqiangplatform.com/tts")
    token = os.environ.get("TTS_ERP_EXECUTOR_TOKEN", "")
    if not token:
        print("TTS_ERP_EXECUTOR_TOKEN 未设置", file=sys.stderr)
        return 2

    # 0. 模块是否已部署
    status, health = call(base, token, "GET", "/healthz")
    step("healthz", status == 200, f"status={status} auth_mode={health.get('auth_mode')}")
    status, eps = call(base, token, "GET", "/endpoints")
    dv = [e["path"] for e in eps.get("endpoints", []) if "/v2/daily-video" in e.get("path", "")]
    step("模块已部署 (/endpoints 含 daily-video)", status == 200 and len(dv) >= 10,
         f"daily-video 路由数={len(dv)}")
    if not dv:
        print_summary()
        return 1

    # 1. 身份
    status, me = call(base, token, "GET", "/v2/daily-video/me")
    step("GET /me", status == 200 and str(me.get("actor", "")).startswith(("key:", "user:")),
         f"status={status} actor={me.get('actor', code_of(me))}")

    if not args.write:
        print("（未加 --write，跳过建批/授权/注册/领取写步骤）")
        print_summary()
        return 0 if all(ok for _, ok, _ in RESULTS) else 1

    # 2. 建批 + 幂等
    req_id = f"TEST-smoke-submit-{args.business_date}"
    batch_body = {"businessDate": args.business_date, "requestId": req_id}
    status, body = call(base, token, "POST", "/v2/daily-video/batches", batch_body)
    batch_id = body.get("batchId")
    step("POST /batches 建批", status == 200 and batch_id,
         f"status={status} batchId={batch_id} code={code_of(body)}")
    if status == 200:
        status2, body2 = call(base, token, "POST", "/v2/daily-video/batches", batch_body)
        step("同 requestId 重放幂等", status2 == 200 and body2.get("batchId") == batch_id,
             f"status={status2} batchId={body2.get('batchId')}")

    # 3. 读回批次与逐视频事实
    if batch_id:
        status, body = call(base, token, "GET", f"/v2/daily-video/batches/{batch_id}")
        counts = body.get("counts", {})
        step("GET /batches/{id}", status == 200 and body.get("batchId") == batch_id,
             f"status={status} phase={body.get('phase')} counts={counts}")
        status, body = call(base, token, "GET", f"/v2/daily-video/batches/{batch_id}/videos")
        items = body.get("items", [])
        proj_ok = all(i.get("productId") == "TEST_SPU_A"
                      and str(i.get("deviceLabel", "")).startswith("设备 …")
                      and "TEST-smoke-serial" not in json.dumps(i) for i in items)
        step("GET /batches/{id}/videos（页面投影：无 marker、设备掩码）",
             status == 200 and proj_ok,
             f"status={status} items={len(items)} proj_ok={proj_ok}")

    # 4. admin 授权 executor grant（grant 给自己的 actor）
    # 已存在且范围一致时只读验证（grant 的 requestId 与 payload 绑定，版本推进后同 key 重放
    # 必然 REQUEST_ID_REUSED，这是幂等合同本身）；范围漂移才用新 requestId 写入。
    status, me = call(base, token, "GET", "/v2/daily-video/me")
    actor = me.get("actor", "")
    want_resources = ["account:TEST-smoke-account-1", "device:TEST-smoke-serial"]
    want_ops = ["precheck_device"]
    status, cur = call(base, token, "GET", "/v2/daily-video/executor-grants")
    row = next((g for g in cur.get("items", []) if g["actor"] == actor), None)
    in_sync = row is not None and row["enabled"] and sorted(row["resources"]) == want_resources \
        and sorted(row["operations"]) == want_ops and row["shopPks"] == [args.shop_pk]
    if in_sync:
        step("GET /executor-grants 授权已在位", True,
             f"actor={actor} rowVersion={row['rowVersion']} resources={row['resources']}")
    else:
        grant_body = {
            "requestId": f"TEST-smoke-grant-{args.business_date}-{uuid.uuid4().hex[:8]}",
            "actor": actor,
            "resources": want_resources,
            "operations": want_ops,
            "shopPks": [args.shop_pk],
            "enabled": True,
            "expectedVersion": row["rowVersion"] if row else 0,
        }
        status, body = call(base, token, "POST", "/v2/daily-video/executor-grants", grant_body)
        step("POST /executor-grants 授权", status == 200 and body.get("actor") == actor,
             f"status={status} rowVersion={body.get('rowVersion')} code={code_of(body)}")

    # 5. 注册执行会话 + 领取（sessionToken 按日确定性生成，保证同 requestId 重放幂等）
    ns = uuid.UUID("6ba7b810-9dad-11d1-80b4-00c04fd430c8")
    session_token = "TEST-smoke-session-" + uuid.uuid5(ns, f"TEST-smoke-session-{args.business_date}").hex
    reg_body = {
        "requestId": f"TEST-smoke-register-{args.business_date}",
        "sessionToken": session_token,
        "protocolVersion": "1",
        "clientInstance": "TEST-smoke-windows",
        "resources": ["device:TEST-smoke-serial", "account:TEST-smoke-account-1"],
        "operations": ["precheck_device"],
        "shopPks": [args.shop_pk],
    }
    status, body = call(base, token, "POST", "/v2/daily-video/executor/sessions", reg_body)
    session_id = body.get("executionSessionId")
    step("POST /executor/sessions 注册", status == 200 and session_id,
         f"status={status} sessionId={session_id} code={code_of(body)}")
    if session_id:
        # 每次新 claim 必须新 key（这是协议要求，不是幂等重放）
        claim_key = f"TEST-smoke-claim-{args.business_date}-{uuid.uuid4().hex[:12]}"
        claim_body = {"requestId": claim_key,
                      "executionSessionId": session_id, "sessionToken": session_token}
        status, body = call(base, token, "POST", "/v2/daily-video/executor/claim", claim_body)
        outcome = body.get("outcome") or body.get("status") or "?"
        reason = body.get("reason", "")
        step("POST /executor/claim", status == 200 and outcome in ("wait", "hold", "done", "claimed", "action"),
             f"status={status} outcome={outcome} reason={reason} keys={sorted(body)[:8]}")

    # 6. holds / resources / events 只读（events 传 cursor=0：服务端不接受缺省 None）
    for path in ("/v2/daily-video/holds", "/v2/daily-video/resources", "/v2/daily-video/events?cursor=0"):
        status, body = call(base, token, "GET", path)
        step(f"GET {path.rsplit('/', 1)[-1].split('?')[0]}", status == 200,
             f"status={status} keys={sorted(body)[:6]}")

    print_summary()
    return 0 if all(ok for _, ok, _ in RESULTS) else 1


def print_summary() -> None:
    passed = sum(1 for _, ok, _ in RESULTS if ok)
    print(f"\n== smoke 结果: {passed}/{len(RESULTS)} PASS ==")
    for name, ok, detail in RESULTS:
        if not ok:
            print(f"  FAIL {name}: {detail}")


if __name__ == "__main__":
    sys.exit(main())
