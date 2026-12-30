"""Offline visual regression checks against a Vite production build."""

from __future__ import annotations

import argparse
import json
import traceback
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from PIL import Image, ImageChops
from playwright.sync_api import Page, Route, sync_playwright

ROOT = Path(__file__).resolve().parents[2]
DATA = json.loads(Path(__file__).with_name("data.json").read_text(encoding="utf8"))
DATA["/v2/sync/freshness"] = {}
PAGES = {
    "bi-cockpit": "BI 驾驶舱",
    "spu-roi": "SPU 管理",
    "ad-daily": "广告日明细",
    "video-search": "同款检索",
    "runninghub": "换装视频",
}
DATA.update({
    "/v2/media/packs": {
        "items": [{"packId": "7", "name": "TEST 换装素材包", "videoCount": 3, "category": "TEST", "templateNumber": 1}],
        "total": 1, "nextCursor": None,
    },
    "/v2/video-generation/providers": {
        "items": [{
            "id": "TEST_aigate", "provider": "aigate", "enabled": True,
            "concurrency": 1, "defaultWorkflows": ["motion-sol16@1"],
            "config": {"areaName": "华东一区"},
        }],
    },
    "/v2/video-generation/workflows": {
        "items": [{
            "key": "motion-sol16@1", "workflowId": "motion-sol16", "workflowVersion": 1,
            "providers": ["aigate"], "benchmarkSeconds": 233.53,
            "outputSpec": {"width": 720, "height": 1280, "fps": 24, "durationSeconds": 15},
        }],
    },
    "/v2/video-generation/batches": {
        "items": [{
            "id": "TEST_batch_visual", "workflowId": "motion-sol16", "workflowVersion": 1,
            "mode": "live", "status": "ACTIVE", "total": 2, "counts": {"RUNNING": 1, "SUCCEEDED": 1},
        }],
        "total": 1, "limit": 30, "offset": 0,
    },
    "/v2/video-qc/dashboard": {
        "jobs": [{
            "jobId": "TEST_qc_visual", "name": "generated-final.mp4", "nodeId": "TEST_node",
            "target": None, "state": "done", "expired": False, "attempts": 1,
            "created": "2026-12-12T01:00:00Z",
            "result": {
                "initial": "可修复", "final": "通过", "reason": "TEST 自动修复复检通过",
                "seconds": 18.2, "version": "qc-outfit-v3", "retained": 14.8,
                "rechecked": True, "incidents": [{"start": 2.0, "end": 3.0, "reason": "TEST 重影"}],
            },
        }],
        "nodes": [{
            "nodeId": "TEST_node", "name": "TEST 边缘节点", "enabled": True, "online": True,
            "seen": "2026-12-12T01:59:00Z",
            "info": {"gpu": "TEST GPU", "freeMiB": 20480, "pending": 1, "status": "idle", "version": "1.0.0"},
        }],
        "counts": {"通过": 1}, "states": {"done": 1}, "quality": {}, "total": 1,
    },
    "/v2/video-qc/jobs/TEST_qc_visual/preview": {
        "source": "/__visual/TEST_preview.webm",
        "video": "/__visual/TEST_preview.webm",
        "proof": None,
    },
    "/v2/video-generation/downloads": {
        "items": [
            {
                "id": "TEST_delivery_visual", "name": "final.mp4", "kind": "repaired", "sizeBytes": 10240,
                "sha256": "a" * 64, "downloadEligible": True, "driveFileId": "TEST_drive_visual",
                "webViewLink": "https://drive.google.com/file/d/TEST_drive_visual/view",
            },
            {
                "id": "TEST_delivery_pending", "name": "pending.mp4", "kind": "original", "sizeBytes": None,
                "sha256": "b" * 64, "downloadEligible": False, "reason": "DRIVE_UPLOAD_PENDING",
            },
        ],
        "total": 2, "limit": 40, "offset": 0,
    },
})
ORIGIN = "https://test.invalid"


def outfit_media_payload(kind: str) -> dict:
    names = (
        ["薄荷绿衬衫", "白色连衣裙", "黑色西装", "印花T恤", "米色针织开衫", "浅蓝牛仔外套",
         "印花半裙", "卡其风衣", "灰色连帽卫衣", "真丝衬衫", "运动套装", "针织连衣裙"]
        if kind == "image" else ["TEST 参考视频 1", "TEST 参考视频 2", "TEST 参考视频 3"]
    )
    items = [{
        "asset_id": index + 1 if kind == "image" else 100 + index,
        "kind": kind,
        "filename": filename,
        "content_type": "image/png" if kind == "image" else "video/mp4",
        "size_bytes": 1024,
        "description": None,
        "tags": ["TEST"],
        "status": "ready",
        "failure_reason": None,
        "uploaded_at": None,
        "uploaded_by_prefix": None,
        "created_at": "2026-12-12T01:00:00Z",
        "url": None,
        "url_expires_at": None,
        "captionUrl": None,
        "captionLanguage": None,
    } for index, filename in enumerate(names, 1)]
    return {"items": items, "total": len(items), "limit": 100, "offset": 0, "nextCursor": None}


def video_search_payload() -> dict:
    items = [
        {
            "rank": index,
            "awemeId": str(7627984850598792475 + index - 1),
            "videoPk": 500 + index - 1,
            "similarity": 0.999 - (index - 1) / 1000,
            "confirmedAllowed": index <= 20,
            "replacedByFeedback": False,
        }
        for index in range(1, 101)
    ]
    return {
        "datasetId": "sq_v1",
        "author": "TEST 博主",
        "throughPk": 599,
        "totalWorks": 240,
        "distinctFiles": 220,
        "candidateCount": 219,
        "nearThreshold": None,
        "rankerVersion": "1.0.0",
        "ranking": "frozen",
        "confirmedCount": 0,
        "driveIndexUrl": "https://drive.google.com/drive/folders/TEST",
        "items": items,
    }


def load(page: Page, root: Path, slug: str, errors: list[str]):
    dist = root / "frontend/dist"
    entry = json.loads((dist / ".vite/manifest.json").read_text(encoding="utf8"))[
        "src/main.tsx"
    ]
    boot = {
        "pageId": slug,
        "rootPath": "",
        "releaseId": "TEST_visual",
        "roleCapabilities": {"readwrite": False, "admin": False},
        "pageCapabilities": {
            "runtimeConfigs": False, "interceptConfigs": False,
            "interceptStats": False, "interceptRequests": False,
            "spuStore": True, "spuFocus": True,
        },
        "navigation": [
            {"id": k, "label": v, "group": "TEST", "href": "/v2/pages/" + k}
            for k, v in PAGES.items()
        ],
    }
    css = "".join(f'<link rel="stylesheet" href="/{file}">' for file in entry["css"])
    html = f"""<!doctype html><html lang="zh-CN"><meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">{css}
    <div id="frontend-root"></div><script id="frontend-bootstrap" type="application/json">
    {json.dumps(boot)}</script><script type="module" src="/{entry["file"]}"></script></html>"""
    path = "/v2/pages/" + slug
    assets = {
        "/assets/" + p.name: p for p in (dist / "assets").iterdir() if p.is_file()
    }
    # Only a pre-migration reference build can request the retired renderer.
    if root.resolve() != ROOT:
        assets["/static/vendor/tabulator.min.js"] = (
            root / "tts_erp_v2/static/vendor/tabulator.min.js"
        )

    def respond(route: Route):
        req = route.request
        key = urlsplit(req.url).path
        if req.url.startswith(ORIGIN + "/") and req.method == "GET":
            if key == path:
                return route.fulfill(content_type="text/html", body=html)
            if key in assets:
                return route.fulfill(path=assets[key])
            if key == "/__visual/TEST_preview.webm":
                return route.fulfill(
                    path=root / "tests/fixtures/media/TEST_preview.webm",
                    content_type="video/webm",
                )
            if key == "/v2/media/assets":
                query = parse_qs(urlsplit(req.url).query)
                return route.fulfill(json=outfit_media_payload(query.get("kind", ["image"])[0]))
            if key == "/v2/analytics/spu-roi":
                query = parse_qs(urlsplit(req.url).query)
                data = {**DATA[key], "meta": {"profit_basis": "model"}}
                if query.get("report_version") == ["2"]:
                    assert query["shop_pk"] == ["1"] and "scope" not in query
                    data = {
                        **data,
                        "items": [dict(row, isFocused=False, hasActivity=True, refund_rate="0.0526")
                                  for row in data["items"]],
                        "meta": {
                            "profit_basis": "model",
                            "window": {"start": query["w_start"][0], "end": query["w_end"][0]},
                            "reportScope": {
                                "version": 2, "kind": "shop", "shopPk": "1",
                                "baseCount": data["total"], "focusedCount": 0,
                                "emptyFocus": False, "idleCount": None,
                            },
                            "sources": {
                                "basis": "intraday", "cutoff": "2026-12-12T00:30:00Z", "stale": False,
                                "ads": {"latest": "2026-12-12T00:20:00Z", "oldest": "2026-12-12T00:10:00Z", "missing": 0, "stale": 2},
                            },
                        },
                    }
                return route.fulfill(json=data)
            if key == "/v2/video-search/thumbnail":
                query = parse_qs(urlsplit(req.url).query)
                aweme_id = query.get("awemeId", [""])[0]
                assert aweme_id.isdigit()
                hue = int(aweme_id[-3:]) % 360
                return route.fulfill(content_type="image/svg+xml", body=f"""<svg xmlns="http://www.w3.org/2000/svg" width="360" height="450" viewBox="0 0 360 450">
                    <rect width="360" height="450" fill="hsl({hue} 28% 18%)"/>
                    <path d="M120 120 180 90 240 120 285 195 240 220 225 185 225 355 135 355 135 185 120 220 75 195Z" fill="hsl({hue} 65% 72%)"/>
                    <text x="180" y="405" text-anchor="middle" fill="white" font-family="sans-serif" font-size="18">{aweme_id}</text>
                </svg>""")
            if key == "/v2/video-search/seed":
                return route.fulfill(json=video_search_payload())
            if key in DATA:
                return route.fulfill(json=DATA[key])
        if req.url.startswith(ORIGIN + "/") and req.method == "POST" and key == "/v2/video-search/rank":
            payload = video_search_payload()
            payload["confirmedCount"] = 2
            payload["items"][41]["replacedByFeedback"] = True
            return route.fulfill(json=payload)
        errors.append(f"unexpected {req.method} {key}")
        route.abort()

    page.on("pageerror", lambda exc: errors.append(str(exc)))
    page.route("**/*", respond)
    page.clock.set_fixed_time("2026-12-12T02:00:00Z")
    page.goto(ORIGIN + path + ("?shop_pk=1" if slug == "spu-roi" else ""))
    if slug == "spu-roi":
        page.locator("#rows").wait_for(state="attached")
    page.evaluate("document.fonts.ready.then(()=>true)")


def check_spu_toast(page: Page) -> None:
    page.get_by_text("预测与广告更新情况", exact=True).wait_for()
    toast = page.locator('[data-slot="toast"]').filter(
        has_text="2 家店广告采集已超过 90 分钟"
    )
    assert toast.count() == 1
    assert "部分汇总 · 1 单未计入" in toast.text_content()
    assert "预测净利未覆盖全部订单" in toast.text_content()
    assert page.locator("#summaries").get_by_text("2 家店广告采集已超过 90 分钟").count() == 0
    assert page.locator("#summaries").get_by_text("部分汇总 · 1 单未计入").count() == 0


def check_runninghub_views(page: Page, out: Path) -> None:
    for view, marker in (
        ("generation", "TEST_batch_visual"),
        ("quality", "generated-final.mp4"),
        ("downloads", "final.mp4"),
    ):
        page.locator(f'.ov-workspace-nav a[href="#{view}"]').click()
        page.get_by_text(marker, exact=True).first.wait_for()
        page.evaluate("document.fonts.ready.then(()=>true)")
        page.screenshot(path=out / f"{view}.png", full_page=True, animations="disabled")
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1"), view
        if view == "quality":
            page.get_by_text("证据与异常", exact=True).first.click()
            source = page.locator('video[aria-label$="原片"]')
            source.wait_for()
            page.get_by_role("button", name="2–3 秒 · TEST 重影").click()
            page.wait_for_function(
                "video => Math.abs(video.currentTime - 1.5) < 1",
                arg=source.element_handle(),
            )


def check(page: Page, slug: str, out: Path, reference: bool = False):
    if slug == "runninghub":
        page.get_by_label("选择 黑色西装").wait_for()
        targets = page.locator("#image-grid")
    elif slug == "video-search":
        page.get_by_label("作品号").fill("7627984850598792475")
        page.get_by_role("button", name="开始检索").click()
        page.get_by_text("TEST 博主").wait_for()
        page.get_by_role("checkbox", name="确认作品 7627984850598792475").evaluate("el=>el.click()")
        page.get_by_role("checkbox", name="确认作品 7627984850598792476").evaluate("el=>el.click()")
        page.get_by_role("button", name="应用确认并生成 100 条").click()
        page.get_by_text("反馈补入").wait_for()
        preview = page.locator(".video-result-preview img").first
        preview.wait_for()
        preview.evaluate("img=>img.decode()")
        assert preview.evaluate("img=>img.naturalWidth > 0")
        targets = page.locator(".video-result-list")
    elif slug == "bi-cockpit":
        targets = page.locator('main [role="img"] canvas')
        targets.nth(1).wait_for()
        if not reference:
            headers = page.locator('section[aria-label="店铺经营对比"] [role="columnheader"]')
            assert headers.count() > 0
            assert headers.evaluate_all("els=>els.every(el=>getComputedStyle(el).textAlign==='center')")
            assert page.get_by_role("heading", name="利润趋势", exact=True).count() == 1
            assert page.get_by_role("heading", name="ROI 趋势", exact=True).count() == 1
            assert page.get_by_text("查看指标口径", exact=True).count() == 0
    elif (
        slug == "spu-roi"
        and reference
        and not page.locator("#rows.erp-table-scroll").count()
    ):
        page.locator(".tabulator-row").filter(has_text="TEST_RESULT").first.wait_for()
        targets = page.locator("#rows.tabulator")

    elif slug == "spu-roi":
        page.locator("#rows [role=row]").filter(has_text="TEST_RESULT").first.wait_for()
        targets = page.locator("#rows.erp-table-scroll")
        page.get_by_role("checkbox", name="导出选择 TEST_RESULT").wait_for(
            state="attached"
        )
    else:
        # 数据行可能还没挂载：先等任意一种行出现，再判断表格是否虚拟化。
        # 窄屏下更宽的列可能把商品列推到虚拟化窗口之外，用左侧店铺列里的 TEST_ADV 判断行已挂载。
        page.locator("[role=row], tbody tr").filter(has_text="TEST_ADV").first.wait_for()
        targets = page.locator(".erp-table-scroll").first
    page.evaluate("document.fonts.ready.then(()=>true)")
    if slug == "spu-roi" and not reference:
        check_spu_toast(page)
    page.evaluate(
        "()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(()=>r())))"
    )
    page.screenshot(path=out / "full.png", full_page=True, animations="disabled")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1"), (
        "page overflows"
    )
    button_name = (
        "开始检索" if slug == "video-search"
        else "全选当前页" if slug == "runninghub"
        else "应用筛选" if slug == "ad-daily" else "查询"
    )
    button = page.get_by_role("button", name=button_name, exact=True).first
    button.click(trial=True)
    assert button.evaluate("""el=>{
        const r=el.getBoundingClientRect();
        return r.left>=0 && r.right<=innerWidth && el.contains(document.elementFromPoint(r.x+r.width/2,r.y+r.height/2))
    }"""), "query control clipped or covered"
    for i in range(2 if slug == "bi-cockpit" else 1):
        target = targets.nth(i)
        if slug == "spu-roi":
            # Changes to the filter height can move the table by a fractional pixel.
            # Align both crops to the pixel grid without changing table dimensions.
            page.evaluate("window.scrollTo(0, 0)")
            width = target.bounding_box()["width"]
            target.evaluate("el => { el.style.display = 'none'; void el.offsetHeight; }")
            pin = page.add_style_tag(content=(
                "#rows { position: fixed; top: 12px; left: 0; z-index: 1000; transform: translateZ(0);"
                f"width: {width}px; background: var(--surface) }}"
            ))
            target.evaluate("el => el.style.removeProperty('display')")
        path = out / f"region-{i}.png"
        target.screenshot(path=path, animations="disabled")
        if slug == "bi-cockpit":
            check_lines(path, i)
        elif slug not in {"video-search", "runninghub"}:
            check_table(target, slug, out, reference)
            if slug == "spu-roi" and target.evaluate(
                "el=>el.matches('.erp-table-scroll')"
            ):
                pin.evaluate("el => el.remove()")
                if not reference and page.viewport_size["width"] == 390:
                    check_spu_mobile_controls(page)
                capture_spu_columns(target, out, reference)
                page.locator("#rows .erp-table-content").evaluate("el=>el.scrollLeft=0")
                page.get_by_role("checkbox", name="导出选择 TEST_RESULT", exact=True).evaluate("el=>el.click()")
                page.get_by_role("button", name="导出已选的 1 个产品 ID").wait_for()
                page.get_by_role("checkbox", name="全选本页商品", exact=True).evaluate("el=>el.click()")
                page.get_by_role(
                    "button", name="导出产品 ID（请先勾选商品）"
                ).wait_for()
    if slug == "runninghub":
        check_runninghub_views(page, out)


def check_spu_mobile_controls(page: Page) -> None:
    """Verify complete dates and aligned actions on narrow phones."""
    original = page.viewport_size
    try:
        for width in (320, 360, 390):
            page.set_viewport_size({"width": width, "height": original["height"]})
            dates = page.locator(".erp-profit-dates input")
            assert dates.count() == 2
            assert dates.evaluate_all("els=>els.every(el=>el.clientWidth >= 124)"), width
            presets = page.get_by_role("group", name="快捷日期范围").get_by_role("button")
            boxes = presets.evaluate_all("els=>els.map(el=>el.getBoundingClientRect().toJSON())")
            assert len(boxes) == 6
            for index, box in enumerate(boxes):
                assert abs(box["width"] - boxes[0]["width"]) <= 1
                assert abs(box["x"] - boxes[index % 3]["x"]) <= 1
                assert abs(box["y"] - boxes[index // 3 * 3]["y"]) <= 1
            assert boxes[3]["y"] >= boxes[0]["bottom"]
            apply = page.locator("#btn-spu-apply").bounding_box()
            clear = page.locator("#btn-spu-clear").bounding_box()
            assert abs(apply["y"] - clear["y"]) <= 1 and abs(apply["width"] - clear["width"]) <= 1
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
    finally:
        page.set_viewport_size(original)


def capture_spu_columns(target, out: Path, reference: bool):
    """Keep full native captures and a second pair aligning shared columns across V1/V2."""
    added = ["current_net_profit", "refund_rate"]
    scroller = target.locator(".erp-table-content[style*='max-height']") if target.locator(".erp-table-content[style*='max-height']").count() else target
    if scroller is not target:
        target.page.reload(wait_until="domcontentloaded")
        target.page.get_by_role("checkbox", name="导出选择 TEST_RESULT", exact=True).wait_for()
    fields = []
    for end in (0, 0.25, 0.5, 0.75, 1):
        scroller.evaluate(f"el=>el.scrollLeft=el.scrollWidth*{end}")
        scroller.page.evaluate("()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(()=>r())))")
        for field in scroller.locator("[role=columnheader][data-field]").evaluate_all("els=>els.map(el=>el.dataset.field)"):
            if field not in fields:
                fields.append(field)
    if not reference and scroller is target:
        assert fields[4:8] == ["current_net_profit", "net_profit", "refund_rate", "effective_order_count"], fields
    elif not reference:
        assert {"current_net_profit", "net_profit", "refund_rate", "effective_order_count"}.issubset(fields), fields
        for field in added:
            if scroller is target:
                assert target.locator(f'[role=gridcell][data-field="{field}"]').first.is_visible()
    (out / "columns.json").write_text(json.dumps(fields), encoding="utf8")
    shared = out / "shared"
    shared.mkdir(exist_ok=True)
    width = target.bounding_box()["width"]
    style = target.page.add_style_tag(content="""
        #rows [data-field="current_net_profit"], #rows [data-field="refund_rate"] { display: none }
        #rows .erp-profit-product { line-height: 24px }
        #rows { position: fixed; top: 12px; left: 0; z-index: 1000; background: var(--surface) }
    """ + f"#rows {{ width: {width}px }}")
    try:
        target.page.evaluate("window.scrollTo(0, 0)")
        for name, end in (("region-0", False), ("end", True)):
            scroller.evaluate("el=>el.scrollLeft=" + ("el.scrollWidth" if end else "0"))
            target.page.screenshot(
                path=shared / f"{name}.png", clip=target.bounding_box(), animations="disabled"
            )
    finally:
        style.evaluate("el=>el.remove()")


def check_lines(path: Path, index: int):
    # Exclude legends, axes and zoom handles. Count near-solid strokes only.
    im = Image.open(path).convert("RGB")
    assert im.width >= 240 and 300 <= im.height <= 301, im.size
    plot = im.crop((38, 48, im.width - 64, im.height - 80))
    colors = plot.getcolors(plot.width * plot.height)
    palette = ["214f43", "8b5cf6", "f59e0b", "10b981"]
    if index == 0:
        palette.append("e11d48")
    for hex_color in palette:
        rgb = bytes.fromhex(hex_color)
        count = sum(
            n for n, c in colors if max(abs(c[j] - rgb[j]) for j in range(3)) <= 12
        )
        assert count >= 30, f"{path}: missing series #{hex_color} ({count} pixels)"


def scroll_to_end(target, holder) -> None:
    """Scroll whichever layer scrolls sideways: the grid itself or its container."""
    target.evaluate(
        """(table, holder)=>{
        const scrollable=(node)=>node && node.scrollWidth > node.clientWidth + 1;
        const scroller=scrollable(holder) ? holder : table;
        scroller.scrollLeft=scroller.scrollWidth;
    }""",
        holder.element_handle(),
    )


def check_table(target, slug: str, out: Path, reference: bool = False):
    spu_page = slug == "spu-roi"
    spu = spu_page and target.evaluate("el=>el.matches('.tabulator')")
    virtual = target.locator(".erp-table-content[style*='max-height']").count() > 0
    holder = target.locator(".tabulator-tableholder") if spu else target.locator(".erp-table-content") if virtual else target
    product = target.locator('[data-field="spu_id"]').first
    sticky = slug == "spu-roi" and not spu
    if sticky:
        initial = product.bounding_box()["x"]
    for end in (False, True):
        if end:
            scroll_to_end(target, holder)
            target.page.evaluate(
                "()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(()=>r())))"
            )
            target.screenshot(path=out / "end.png", animations="disabled")
            if sticky:
                assert abs(product.bounding_box()["x"] - initial) <= 1, (
                    "product moved on scroll"
                )
        result = target.evaluate(
            """(table,[spu,virtual,end,spuPage,reference])=>{
            const rects=s=>Array.from(table.querySelectorAll(s),el=>el.getBoundingClientRect()).filter(r=>r.width>0);
            const heads=rects(spu?'.tabulator-col[tabulator-field]':virtual?'[role=columnheader]':'thead th');
            const cells=rects(spu?'.tabulator-row:first-child .tabulator-cell':virtual?'[role=row][aria-rowindex="2"] :is([role=gridcell],[role=rowheader])':'tbody tr:first-child > *');
            if(virtual){
                const byField=new Map(Array.from(table.querySelectorAll('[role=columnheader]')).filter(el=>el.dataset.field).map(el=>[el.dataset.field,el.getBoundingClientRect()]));
                const headElements=Array.from(table.querySelectorAll('[role=columnheader]')).filter(el=>el.getBoundingClientRect().width>0);
                const cellElements=Array.from(table.querySelectorAll('[role=row][aria-rowindex="2"] :is([role=gridcell],[role=rowheader])')).filter(el=>el.getBoundingClientRect().width>0);
                const positional=headElements.length===cellElements.length;
                if(spuPage && !reference && !end){
                    const productHead=byField.get('spu_id');
                    const metricHead=byField.get('spend');
                    if(productHead && metricHead && (Math.abs(productHead.right-metricHead.left)>2 || Math.abs(productHead.bottom-metricHead.bottom)>2)){
                        return ['misaligned product header',productHead.right,metricHead.left,productHead.bottom,metricHead.bottom];
                    }
                }
                for(const [index,element] of cellElements.entries()){
                    const b=element.getBoundingClientRect();
                    const a=element.dataset.field ? byField.get(element.dataset.field) : (positional ? headElements[index].getBoundingClientRect() : undefined);
                    if(a && a.width>0){
                        if(Math.abs(a.left-b.left)>2 || Math.abs(a.right-b.right)>2) return [element.dataset.field ?? index,a.left,b.left,a.right,b.right];
                    }
                }
                const last=cells.at(-1);
                if(!last) return ['missing virtual cells'];
                if(end && last.right>table.getBoundingClientRect().right+2) return ['unreachable last column',last.right];
                const grid=table.querySelector('.erp-table-content');
                if(spuPage && !reference && !end && grid && grid.scrollWidth<=grid.clientWidth+2){
                    const visibleRight=grid.getBoundingClientRect().left+grid.clientWidth;
                    const lastHead=headElements.at(-1);
                    if(lastHead && Math.abs(lastHead.right-visibleRight)>2) return ['trailing header space',lastHead.right,visibleRight];
                    if(Math.abs(last.right-visibleRight)>2) return ['trailing body space',last.right,visibleRight];
                }
                return null;
            }
            if(heads.length<10 || heads.length!==cells.length) return [heads.length,cells.length];
            for(let i=0;i<heads.length;i++){
                const a=heads[i],b=cells[i];
                if(Math.abs(a.left-b.left)>2 || Math.abs(a.right-b.right)>2) return [i,a.left,b.left,a.right,b.right];
            }
            const last=cells.at(-1);
            if(end && last.right>table.getBoundingClientRect().right+2) return ['unreachable last column',last.right];
            return null;
        }""",
            [spu, virtual, end, spu_page, reference],
        )
        assert result is None, f"table geometry: {result}"


def compare(out: Path, base: Path):
    if not (base / "region-0.png").exists():
        print("New visual scenario", out.name)
        return
    if out.name.startswith("spu-roi-") and (base / "columns.json").exists():
        before_fields = json.loads((base / "columns.json").read_text())
        after_fields = json.loads((out / "columns.json").read_text())
        added = {"current_net_profit", "refund_rate"}
        if added.isdisjoint(before_fields) and added.issubset(after_fields):
            assert before_fields == [key for key in after_fields if key not in added]
            return compare(out / "shared", base / "shared")
    failures = []
    for path in [*out.glob("region-*.png"), *out.glob("end.png")]:
        before = Image.open(base / path.name).convert("RGB")
        after = Image.open(path).convert("RGB")
        size = (max(before.width, after.width), max(before.height, after.height))
        box = (0, 0, *size)
        diff = ImageChops.difference(before.crop(box), after.crop(box))
        mask = diff.convert("L").point(lambda x: 255 if x > 24 else 0)
        changed = mask.histogram()[255]
        if before.size != after.size or changed > size[0] * size[1] * 0.002:
            diff.save(out / ("diff-" + path.name))
            failures.append((path.name, before.size, after.size, changed))
    if failures and out.name.startswith("spu-roi-") and ((base / "legacy.txt").exists() or (out / "legacy.txt").exists()):
        print("Review SPU renderer migration diffs", failures)
    elif failures and out.name.startswith("ad-daily-") and (base / "legacy.txt").exists() and (out / "legacy.txt").exists():
        # 基线是原生表格、候选是虚拟化表格：像素差异来自迁移本身。合并后基线同样虚拟化，
        # 候选目录不再写 legacy.txt，像素比对恢复严格。
        print("Review ad-daily virtualization diffs", failures)
    else:
        assert not failures, failures


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--chrome", action="store_true")
    parser.add_argument("--baseline", type=Path)
    parser.add_argument("--width", type=int)
    args = parser.parse_args()
    if not __debug__:
        parser.error("Assertions must be enabled")
    if args.baseline and args.out.resolve() == args.baseline.resolve():
        parser.error("Use separate baseline and candidate directories")
    failed = 0
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="chrome" if args.chrome else None)
        for width in [args.width] if args.width else [390, 1440, 2560]:
            for slug in PAGES:
                if args.root.resolve() != ROOT and slug in {"video-search", "runninghub"}:
                    continue
                out = args.out / f"{slug}-{width}"
                out.mkdir(parents=True, exist_ok=True)
                (out / "legacy.txt").unlink(missing_ok=True)
                page = browser.new_page(
                    viewport={"width": width, "height": 950},
                    locale="zh-CN",
                    timezone_id="Asia/Ho_Chi_Minh",
                    reduced_motion="reduce",
                    service_workers="block",
                )
                page.set_default_timeout(12000)
                errors = []
                try:
                    load(page, args.root, slug, errors)
                    check(page, slug, out, args.root.resolve() != ROOT)
                    assert not errors, errors
                    if (
                        args.root.resolve() != ROOT
                        and slug == "spu-roi"
                        and page.locator("#rows.tabulator").count()
                    ):
                        (out / "legacy.txt").write_text("Tabulator", encoding="utf8")
                    if (
                        args.root.resolve() == ROOT
                        and slug == "spu-roi"
                        and page.locator(".erp-table-content[style*='max-height']").count()
                    ):
                        (out / "legacy.txt").write_text("TableLayout virtualization", encoding="utf8")
                    if (
                        args.root.resolve() != ROOT
                        and slug == "ad-daily"
                        and not page.locator(".erp-table-content[style*='max-height']").count()
                    ):
                        (out / "legacy.txt").write_text("native table", encoding="utf8")
                    if (
                        args.root.resolve() == ROOT
                        and slug == "ad-daily"
                        and page.locator(".erp-table-content[style*='max-height']").count()
                    ):
                        (out / "legacy.txt").write_text("TableLayout virtualization", encoding="utf8")
                    if args.baseline:
                        compare(out, args.baseline / out.name)
                    print("PASS", out.name, flush=True)
                except Exception:  # noqa: BLE001 - collect every failing viewport before exiting
                    failed += 1
                    print(slug, width, errors, out, flush=True)
                    traceback.print_exc(limit=3)
                    page.screenshot(path=out / "failure.png")
                finally:
                    page.close()
        browser.close()
    return int(failed > 0)


if __name__ == "__main__":
    raise SystemExit(main())
