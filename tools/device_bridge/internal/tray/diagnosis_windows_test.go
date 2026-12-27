package tray

import (
	"strings"
	"testing"

	"github.com/brakchen/tts-erp/tools/device_bridge/internal/localapi"
)

func TestPhoneHealthIsNotInferredFromUSB(t *testing.T) {
	s := state{Status: Status{State: "connected"}, GatewayOnline: true, PolicyAllowed: true, ScanState: "ok", ReportState: "sent"}
	d := device{Serial: "A", ADBState: "device", Managed: true, RemoteAllowed: true}
	if got := s.phone(d).label; got != "等待回执" {
		t.Fatal(got)
	}
	d.Reported = true
	for route, want := range map[string]string{"active": "已分配给本机", "unconfirmed": "检查店铺授权", "legacy": "仍由旧桥接管理", "disabled": "绑定已停用", "pending": "等待分配", "conflict": "主机归属冲突", "other_host": "归属其他主机", "": "归属未确认", "unknown": "归属未确认"} {
		d.RouteState = route
		if got := s.phone(d); got.label != want || got.advice == "" {
			t.Errorf("%s: %+v", route, got)
		}
	}
	d.RouteState = "active"
	for _, tc := range []struct {
		want  string
		delta func(*state, *device)
	}{
		{"通道未连接", func(s *state, d *device) { s.GatewayOnline = false }},
		{"上报失败", func(s *state, d *device) { s.ReportState = "failed" }},
		{"已暂停", func(s *state, d *device) { s.Paused = true }},
		{"未开启上报", func(s *state, d *device) { d.Managed = false }},
		{"本机未允许", func(s *state, d *device) { d.RemoteAllowed = false }},
		{"等待扫描", func(s *state, d *device) { s.ScanState = "error" }},
		{"待手机授权", func(s *state, d *device) { d.ADBState = "unauthorized" }},
	} {
		a, b := s, d
		tc.delta(&a, &b)
		if a.phone(b).label != tc.want {
			t.Error(tc.want)
		}
	}
}

func TestNativeConnectionAdviceAndFilters(t *testing.T) {
	p := hiddenPanel(t, 96)
	p.online = true
	p.state = state{Status: Status{State: "connected"}, GatewayOnline: true, PolicyAllowed: true, ScanState: "ok", ReportState: "sent", ReportedCount: 2}
	a := device{Serial: "A", Managed: true, RemoteAllowed: true, ADBState: "device", Reported: true, RouteState: "active"}
	b := a
	b.Serial = "B"
	b.RouteState = "unconfirmed"
	p.devices = []device{a, b}
	p.render()

	p.rows([]string{"A", "B"}, 1)
	p.selectionChanged()
	if !strings.Contains(p.text("advice"), "检查店铺授权") || !strings.Contains(p.text("report"), "待核对归属") {
		t.Fatal(p.text("advice"), p.text("report"))
	}
	p.send = func(r localapi.Request) {}
	p.event("logsTab", 0)
	p.reply([]byte(`{"id":"` + p.rid + `","data":["远控 #1 · 收到请求","ADB 扫描完成","ERP 收到 2 台"]}`))
	for key, part := range map[string]string{"deviceEvents": "ADB", "sessionEvents": "远控", "serverEvents": "ERP"} {
		p.event(key, 0)
		if got := p.text("events"); !strings.Contains(got, part) || strings.Contains(got, "\n") {
			t.Error(key, got)
		}
	}
	p.event("allEvents", 0)
	if strings.Count(p.text("events"), "\n") != 2 {
		t.Error("missing records")
	}
	p.start()
	p.fail("TIMEOUT")
	if len(p.devices) > 0 || strings.Contains(p.text("channel"), "已连接") {
		t.Fatal("stale devices")
	}
}
