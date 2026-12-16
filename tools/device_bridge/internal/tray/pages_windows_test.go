package tray

import (
	"encoding/json"
	"github.com/brakchen/tts-erp/tools/device_bridge/internal/localapi"
	"github.com/lxn/win"
	"strings"
	"testing"
	"time"
)

func TestNativeActions(t *testing.T) {
	p := hiddenPanel(t, 96)
	var req localapi.Request
	p.send = func(r localapi.Request) { req = r }
	answer := func(data string) { p.reply([]byte(`{"id":"` + req.ID + `","data":` + data + "}")) }
	refresh := func(version string) {
		p.start()
		answer(`{"state":"connected","canManage":true,"localVersion":` + version + `,"sessions":[{"sid":"one","serial":"USB"},{"sid":"two","serial":"WiFi"}],"receiptResult":"applied","receiptVersion":4}`)
		answer(`{"localVersion":` + version + `,"items":[{"serial":"USB","managed":true,"adbState":"device"}]}`)
		answer(`{"localVersion":` + version + `,"adbPort":5037,"logDays":7}`)
	}
	refresh("3")
	if !strings.Contains(p.text("receipt"), "已生效") {
		t.Fatal(p.text("receipt"))
	}
	p.msg("edit", win.BM_CLICK, 0, 0)
	if p.page != "edit" {
		t.Fatal("edit click failed", p.deviceIndex(), p.manage, p.page, p.op, win.IsWindowEnabled(win.HWND(p.fields["edit"])), p.text("feedback"))
	}
	if win.IsWindowEnabled(win.HWND(p.fields["remote"])) {
		t.Fatal("policy bypass")
	}
	p.event("cancel", 0)
	p.devices[0].RemoteAllowed = true
	p.msg("edit", win.BM_CLICK, 0, 0)
	if !p.checked("remote") || !win.IsWindowEnabled(win.HWND(p.fields["remote"])) {
		t.Fatal("cannot opt out before policy sync")
	}
	p.msg("remote", win.BM_CLICK, 0, 0)
	if p.checked("remote") {
		t.Fatal("remote opt-out failed")
	}
	p.event("cancel", 0)
	p.event("configTab", 0)
	p.put("wifi", "192.168.0.2，192.168.0.3")
	if !p.dirty {
		t.Fatal("no edit notification")
	}
	refresh("4")
	if !strings.Contains(p.text("wifi"), "192") || !p.unsaved {
		t.Fatal("lost draft")
	}
	p.event("save", 0)
	if req.Op != "settings.set" || *req.Version != 3 {
		t.Fatal("lost optimistic lock", req.Op)
	}
	p.reply([]byte(`{"id":"` + req.ID + `","error":{"code":"LOCAL_VERSION_CONFLICT"}}`))
	if !p.unsaved {
		t.Fatal("lost conflict")
	}
	p.event("devicesTab", 0)
	p.msg("sessions", win.LB_SETCURSEL, 1, 0)
	p.event("disconnect", 0)
	if req.Op != "disconnect" || string(req.Args) != `{"sid":"two"}` {
		t.Fatal("wrong session", req.Op, string(req.Args))
	}
}
func TestNativeRegistration(t *testing.T) {
	p := hiddenPanel(t, 120)
	var req localapi.Request
	p.send = func(r localapi.Request) { req = r }
	p.start()
	reply := func(data string) { p.reply([]byte(`{"id":"` + req.ID + `","data":` + data + "}")) }
	reply(`{"state":"attention","register":true,"canManage":true,"hostname":"test"}`)
	reply("{}")
	reply("{}")
	if p.page != "pair" {
		t.Fatal(p.page)
	}
	p.put("token", "dummy")
	if !p.unsaved {
		t.Fatal("missing EN_CHANGE")
	}
	p.msg("register", win.BM_CLICK, 0, 0)
	var a map[string]any
	if req.Op != "enroll" || json.Unmarshal(req.Args, &a) != nil || len(a) != 4 || a["base"] != "https://chen.daqiangplatform.com/tts" || a["token"] != "dummy" || a["displayName"] != "test" || a["confirm"] != true || p.text("token") != "" || p.fields["shops"] != 0 {
		t.Fatal("expected one-step connection without shop selection")
	}
	p.fail("ERP_TOKEN_INVALID")
	p.put("token", "dummy")
	if !p.unsaved {
		t.Fatal("missing EN_CHANGE")
	}
	p.expiry = time.Now().Add(-time.Second)
	p.tick()
	if p.text("token") != "" {
		t.Fatal("expired token")
	}
}
func TestNativePermissionsAndResults(t *testing.T) {
	p := hiddenPanel(t, 144)
	var req localapi.Request
	p.send = func(r localapi.Request) { req = r }
	reply := func(data string) { p.reply([]byte(`{"id":"` + req.ID + `","data":` + data + "}")) }
	click := func(k string) { p.msg(k, win.BM_CLICK, 0, 0) }
	refresh := func(admin string) {
		p.start()
		reply(`{"state":"connected","canManage":` + admin + `,"receiptResult":"rejected","receiptReason":"DENIED","policyAllowed":true}`)
		reply(`{"items":[{"serial":"USB","adbState":"unauthorized"},{"serial":"WiFi","adbState":"offline"}]}`)
		reply(`{"adbPort":5037,"logDays":7}`)
	}
	refresh("false")
	for _, key := range []string{"save", "edit", "sync", "export"} {
		if win.IsWindowEnabled(win.HWND(p.fields[key])) {
			t.Fatal("operator permission", key)
		}
	}
	click("logsTab")
	if req.Op != "logs" {
		t.Fatal("operator cannot open logs", req.Op)
	}
	reply(`["TEST_心跳上报"]`)
	if !strings.Contains(p.text("events"), "TEST_心跳上报") {
		t.Fatal(p.text("events"))
	}
	refresh("false")
	if req.Op != "logs" {
		t.Fatal("operator cannot refresh logs", req.Op)
	}
	reply(`["TEST_配置拉取"]`)
	if !strings.Contains(p.text("events"), "TEST_配置拉取") || win.IsWindowEnabled(win.HWND(p.fields["export"])) {
		t.Fatal("operator logs or export permission")
	}
	click("devicesTab")
	click("pause")
	if req.Op != "pause" || req.Version == nil {
		t.Fatal(req.Op)
	}
	reply("{}")
	refresh("true")
	click("configTab")
	if !strings.Contains(p.text("receipt"), "DENIED") {
		t.Fatal("rejection")
	}
	click("sync")
	if req.Op != "config.sync" {
		t.Fatal(req.Op)
	}
	reply(`{"queued":true}`)
	refresh("true")
	click("logsTab")
	if req.Op != "logs" {
		t.Fatal(req.Op)
	}
	reply(`["line1","line2"]`)
	if !strings.Contains(p.text("events"), "line2") {
		t.Fatal("log")
	}
	click("export")
	if req.Op != "diagnose" {
		t.Fatal(req.Op)
	}
	reply(`{"file":"diagnosis.json"}`)
	if !strings.Contains(p.text("feedback"), "diagnosis.json") {
		t.Fatal("export")
	}
	p.fail("SERVICE_UNAVAILABLE")
	if p.online || win.IsWindowEnabled(win.HWND(p.fields["pause"])) {
		t.Fatal("stale status")
	}
}

func TestNativeAddressChange(t *testing.T) {
	p := hiddenPanel(t, 96)
	p.online = true
	p.manage = true
	p.state.Register = true
	p.navigate("pair")
	p.put("token", "dummy")
	p.put("base", "https://invalid.example")
	if p.text("token") != "" || p.unsaved {
		t.Fatal("token must be cleared on address change")
	}
	p.put("token", "dummy")
	p.msg("later", win.BM_CLICK, 0, 0)
	if p.page != "devices" || p.text("token") != "" {
		t.Fatal("defer")
	}
}

func TestSyncReasonVisible(t *testing.T) {
	var s state
	if err := json.Unmarshal([]byte(`{"state":"retrying","syncError":"配置回执 · 版本冲突","pending":1}`), &s); err != nil {
		t.Fatal(err)
	}
	if s.Label() != "配置回执 · 版本冲突" || s.why() != s.Label() {
		t.Fatal(s.Label(), s.why())
	}
}
