package agent

import (
	"context"
	"encoding/json"
	"errors"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/brakchen/tts-erp/tools/device_bridge/internal/adb"
	"github.com/brakchen/tts-erp/tools/device_bridge/internal/control"
	"github.com/brakchen/tts-erp/tools/device_bridge/internal/erp"
	"github.com/brakchen/tts-erp/tools/device_bridge/internal/localapi"
)

func readLog(t *testing.T, c *Controller) string {
	t.Helper()
	lines, err := c.diagnostics("logs")
	if err != nil {
		t.Fatal(err)
	}
	return strings.Join(lines.([]string), "\n")
}

func TestHeartbeatRoutesFollowCurrentSnapshot(t *testing.T) {
	c := &Controller{Dir: t.TempDir()}
	phones := []adb.Device{{Serial: "TESTONE", State: "device"}, {Serial: "TESTTWO", State: "device"}}
	routes := map[string]string{"TESTONE": "active", "TESTTWO": "unconfirmed", "IGNORED": "active"}
	var scanErr, sendErr error
	r := Reporter{Interval: 30 * time.Second, trace: c.trace, event: c.event}
	r.Scan = func(context.Context) ([]adb.Device, error) { return phones, scanErr }
	r.Send = func(context.Context, map[string]any) (erp.Result, error) {
		r.routes = routes
		return erp.Result{}, sendErr
	}
	now := time.Now()
	step := func(sec int) {
		t.Helper()
		if err := r.Step(t.Context(), now.Add(time.Duration(sec)*time.Second), c.Local); err != nil {
			t.Fatal(err)
		}
		c.scanReport, c.Seen = r.scanReport, r.Seen
	}
	step(0)
	step(1)
	status, _ := c.handle(t.Context(), localapi.Request{Op: "status"})
	data := status.(map[string]any)
	if data["reportState"] != "sent" || data["scanState"] != "ok" || data["reportedCount"] != 2 || data["lastScan"] != now.Add(time.Second) {
		t.Fatal("status mismatch")
	}
	devices, _ := c.handle(t.Context(), localapi.Request{Op: "devices"})
	items := devices.(map[string]any)["items"].([]map[string]any)
	if len(items) != 2 || items[0]["routeState"] != "active" || items[1]["reported"] != true || items[1]["routeState"] != "unconfirmed" {
		t.Fatal(items)
	}
	phones[1].Serial = "REPLACEMENT"
	step(2)
	if c.reportState != "pending" || len(c.reported) != 0 {
		t.Fatal("stale route displayed on device replacement")
	}
	routes = nil // Older ERP still acknowledges the submitted snapshot.
	step(3)
	if v, ok := c.reported["REPLACEMENT"]; !ok || v != "" {
		t.Fatal(c.reported)
	}
	sendErr = context.DeadlineExceeded
	step(33)
	if c.reportState != "failed" || len(c.reported) != 0 || !strings.Contains(r.syncError(), "超时") {
		t.Fatal(c.reportState, r.syncError())
	}
	sendErr = nil
	scanErr = errors.New("TESTSECRET")
	phones = nil
	step(36)
	if c.scanReason != "ADB_UNAVAILABLE" || c.scanState != "error" || len(c.reported) != 0 {
		t.Fatal(c.scanReport)
	}
	scanErr = nil
	phones = []adb.Device{{Serial: "TESTONE", State: "device"}, {Serial: "REPLACEMENT", State: "device"}}
	routes = map[string]string{"TESTONE": "TESTSECRET", "REPLACEMENT": "conflict"}
	step(37)
	step(38)
	if c.reported["TESTONE"] != "" || c.reported["REPLACEMENT"] != "conflict" {
		t.Fatal("unknown route escaped")
	}
	text := readLog(t, &Controller{Dir: c.Dir})
	for _, want := range []string{"归属本机 1 台", "待核对归属 1 台", "接入 1 台，移除 1 台", "未返回设备归属", "请求超时", "扫描失败", "扫描恢复"} {
		if !strings.Contains(text, want) {
			t.Fatal(want, text)
		}
	}
	if strings.Count(text, "设备变化") != 1 || strings.Contains(text, "TEST") {
		t.Fatal(text)
	}
}

func TestStreamLogRejectsPrivateFieldsAndSurvivesRestart(t *testing.T) {
	c := &Controller{Dir: t.TempDir(), State: "connected", Policy: true}
	id := control.Identity{Serial: "PRIVATEDEVICE", SID: "PRIVATESID", StreamID: "PRIVATEID"}
	c.Seen = []adb.Device{{Serial: id.Serial, State: "device"}}
	c.targets = map[string]string{id.Serial: "INVALID TARGET"} // no ADB connection
	for _, paused := range []bool{true, false} {
		c.Local.Paused = paused
		if _, err := c.OpenStream(t.Context(), id, "PRIVATEUSER", time.Now().Add(time.Minute)); err == nil {
			t.Fatal("unexpected connection")
		}
	}
	if len(c.slots) != 0 {
		t.Fatal("slot leaked")
	}
	c.event("stream.ready", 3, 401)
	c.event("stream.upload", 3, 912, 12, 47)
	c.event("stream.finish", 3, 10, 37)
	c.event("INVALID PRIVATEUSER")
	c = &Controller{Dir: c.Dir}
	text := readLog(t, c)
	for _, want := range []string{"远控 #1", "本机已暂停", "远控 #2", "ADB 设备核验失败", "401 毫秒", "912 KiB", "关键帧 12 个", "最长写入 47 毫秒", "10 秒", "37 个视频帧"} {
		if !strings.Contains(text, want) {
			t.Fatal(want, text)
		}
	}
	if strings.Contains(text, "PRIVATE") {
		t.Fatal("private data in logs")
	}
	out, err := c.diagnostics("diagnose")
	if err != nil {
		t.Fatal(err)
	}
	raw, err := os.ReadFile(out.(map[string]string)["file"])
	if err != nil || !json.Valid(raw) || !strings.Contains(string(raw), "ADB 设备核验失败") || strings.Contains(string(raw), "PRIVATE") {
		t.Fatal("invalid diagnostic export", err)
	}
}

func TestJournalBoundsAndValidation(t *testing.T) {
	now := time.Now().UTC()
	for _, bad := range []string{"", "garbage", "stream.ready 1", "stream.ready 1 2 3", "stream.ready 1 a", "stream.request -1", "stream.request 100000000000", "pause PRIVATE", "start\nresume"} {
		if localEvent(now.Format(time.RFC3339)+" "+bad) != "" {
			t.Fatal("accepted", bad)
		}
	}
	c := &Controller{Dir: t.TempDir(), Local: Local{LogDays: 2}}
	path := func(n int) string { return filepath.Join(c.Dir, now.AddDate(0, 0, n).Format("events-2006-01-02.log")) }
	for _, n := range []int{-1, -2} {
		if err := os.WriteFile(path(n), []byte(now.AddDate(0, 0, n).Format(time.RFC3339)+" start\n"), 0600); err != nil {
			t.Fatal(err)
		}
	}
	c.record("enroll")
	if _, err := os.Stat(path(-2)); !errors.Is(err, os.ErrNotExist) {
		t.Fatal("expired file retained")
	}
	if !strings.Contains(readLog(t, c), "服务启动") {
		t.Fatal("old format unavailable")
	}
	if err := os.WriteFile(path(0), []byte(strings.Repeat(now.Format(time.RFC3339)+" pause\n", 105)), 0600); err != nil {
		t.Fatal(err)
	}
	c.event("stream.request", 5)
	if lines := strings.Split(readLog(t, c), "\n"); len(lines) != 100 || !strings.Contains(lines[0], "远控 #5") {
		t.Fatal("wrong history order or limit", len(lines))
	}
	if err := os.WriteFile(path(0), []byte(strings.Repeat("X", 65536)), 0600); err != nil {
		t.Fatal(err)
	}
	c.event("stream.request", 6)
	if info, err := os.Stat(path(0)); err != nil || info.Size() != 65536 || !strings.Contains(readLog(t, c), "远控 #6") {
		t.Fatal("cap or live fallback broken")
	}
}

func TestStreamDiagnosticsDistinguishNetworkStages(t *testing.T) {
	c := &Controller{Dir: t.TempDir()}
	c.event("stream.receive")
	c.event("stream.keepalive")
	c.event("stream.send")
	log := readLog(t, c)
	for _, description := range []string{"接收指令或续租", "发送保活消息", "发送画面失败"} {
		if strings.Count(log, description) != 1 {
			t.Fatal(log)
		}
	}
}

func TestGatewayFailuresLogTransitionsOnly(t *testing.T) {
	c := &Controller{Dir: t.TempDir()}
	c.event("channel.http", 403)
	c.event("channel.http", 403)
	c.event("channel.http", 502)
	c.event("route.up")
	c.event("route.down")
	c.event("channel.http", 403)
	c.event("stream.gateway")
	c.event("stream.gateway")
	log := readLog(t, c)
	if strings.Count(log, "HTTP 403") != 2 || strings.Count(log, "HTTP 502") != 1 || strings.Count(log, "无法向网关发送会话信息") != 2 {
		t.Fatal(log)
	}
}
