"""Run from tools/device_bridge with Python Playwright and Edge."""
from pathlib import Path

from playwright.sync_api import sync_playwright

fixture = """
window.chrome.webview={postMessage(raw){
 const {id,op,args}=JSON.parse(raw)
 const data={
 status:{canManage:!window.testOperator,register:!!window.unpaired,state:'connected',hostname:'TEST',policyAllowed:false,pending:1},
 devices:{items:window.noDevices?[]:[{serial:'TEST123',alias:'<img>',adbState:'unauthorized',managed:true}]},
 'config.show':{source:'device.agent.v1',logDays:7,adbPort:5037},
 'enroll.shops':{items:[{id:7,name:'TEST_SHOP'}]},enroll:{registered:true},
 logs:['TEST']
 }[op]
 const code=op==='logs'&&window.rejectLogs?'FORBIDDEN':window.denied?'FORBIDDEN':window.offline?'SERVICE_UNAVAILABLE':{'config.sync':'FORBIDDEN','device.set':'LOCAL_VERSION_CONFLICT'}[op]
 queueMicrotask(()=>agentReply({id,data,error:code?{code}:null}))
}}
"""

with sync_playwright() as p:
    browser = p.chromium.launch(channel="msedge")
    for scale in (1, 1.25, 1.5):
        width = int(1080 / scale)
        page = browser.new_page(
            viewport={"width": width, "height": int(760 / scale)},
            device_scale_factor=scale,
        )
        page.set_default_timeout(3000)
        page.on("pageerror", lambda e: print(e))
        page.add_init_script(fixture)
        page.goto(Path(__file__).with_name("index.html").resolve().as_uri())

        page.get_by_text("待授权，请在手机确认").wait_for()
        assert page.locator("img").count() == 0
        page.locator("tbody button").press("Enter")
        assert page.locator("#remote").is_disabled()
        page.locator("#alias").fill("TEST2")
        page.locator("#alias").press("Enter")
        page.get_by_text("设置已被修改", exact=False).wait_for()
        assert "TEST2" not in page.locator("tbody").inner_text()
        page.get_by_text("参数配置", exact=True).first.click()
        page.locator("#sync").press("Enter")
        page.get_by_text("权限不足", exact=False).wait_for()
        assert page.evaluate("document.documentElement.scrollWidth") <= width
        page.get_by_text("设备管理", exact=True).click()
        page.evaluate("window.noDevices=true")
        page.locator("#refresh").click()
        page.locator("#empty").wait_for()
        page.evaluate("window.unpaired=true")
        page.locator("#refresh").click()
        page.locator("#pair").wait_for()
        address = page.locator("#base")
        assert address.input_value() == "https://chen.daqiangplatform.com/tts"
        page.locator("#code").fill("TEST_TOKEN")
        page.locator("#register").click()
        assert page.locator("#shops input").is_checked()
        page.locator("#register").click()
        assert not page.locator("#code").input_value()
        address.fill("https://example.invalid/tts")
        page.locator("#refresh").click()
        assert address.input_value() == "https://example.invalid/tts"
        page.evaluate("window.unpaired=false;window.rejectLogs=true")
        page.locator("#refresh").click()
        page.locator("nav button").nth(1).click()
        page.locator("#wifi").fill("192.168.1.90")
        page.locator("#refresh").click()
        assert page.locator("#wifi").input_value() == "192.168.1.90"
        page.locator("#discard").click()
        assert not page.locator("#wifi").input_value()
        page.locator("nav button").nth(2).click()
        page.evaluate("refresh(true)")
        assert page.locator("#content").is_visible()
        assert "权限不足" in page.locator("#events").inner_text()
        page.evaluate("window.testOperator=true;window.noDevices=false")
        page.locator("#refresh").click()
        assert page.locator("#sync").is_disabled()
        assert page.locator("#wifi").is_disabled()
        assert page.locator("#export").is_disabled()
        page.locator("nav button").first.click()
        assert page.locator("tbody button").is_disabled()
        assert page.locator("#pause").is_enabled()
        page.evaluate("window.denied=true")
        page.locator("#refresh").click()
        page.get_by_text("TtsDeviceAgentUsers", exact=False).wait_for()
        page.evaluate("window.denied=false;window.offline=true")
        page.locator("#refresh").click()
        page.get_by_text("本机服务离线", exact=False).wait_for()
        page.close()
        print(scale, "OK")
    browser.close()
