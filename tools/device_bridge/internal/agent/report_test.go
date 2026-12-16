package agent

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"github.com/brakchen/tts-erp/tools/device_bridge/internal/adb"
	"github.com/brakchen/tts-erp/tools/device_bridge/internal/erp"
	"os"
	"strings"
	"testing"
	"time"
)

func TestSnapshots(t *testing.T) {
	now := time.Now()
	cfg := Local{Aliases: map[string]string{"TESTPRIVATE": "TEST_excluded"}, Managed: map[string]bool{"TESTPHONE01": true, "TESTPHONE02": false}}
	list := []adb.Device{{Serial: "TESTPHONE01", State: "device"}, {Serial: "TESTPHONE02", State: "offline"}, {Serial: "TESTPRIVATE", State: "device"}}
	var sent []string
	var fail error
	h := Reporter{Epoch: 9, Interval: 30 * time.Second, Scan: func(context.Context) ([]adb.Device, error) { return list, fail },
		Send: func(_ context.Context, b map[string]any) (erp.Result, error) {
			raw, _ := json.Marshal(b)
			sent = append(sent, string(raw))
			if len(sent) == 1 {
				return erp.Result{Status: 429, RetryAfter: 20 * time.Second}, errors.New("retry")
			}
			return erp.Result{}, nil
		}}
	step := func(sec int) {
		if err := h.Step(t.Context(), now.Add(time.Duration(sec)*time.Second), cfg); err != nil {
			t.Fatal(err)
		}
	}
	step(0)
	list = nil
	step(1)
	step(3)
	step(19)
	if len(sent) != 1 {
		t.Fatal("retry before deadline")
	}
	step(20)
	fail = errors.New("adb")
	step(21)
	step(22)
	if len(sent) != 3 || strings.Contains(sent[0], "TESTPRIVATE") || !strings.Contains(sent[0], "TESTPHONE02") || !strings.Contains(sent[1], `"devices":[]`) || strings.Contains(sent[2], "devices") || !strings.Contains(sent[2], "ADB_UNAVAILABLE") {
		t.Fatal(sent)
	}
	step(51)
	if len(sent) != 3 {
		t.Fatal("early")
	}
	step(52)
	if len(sent) != 4 {
		t.Fatal("missing stable cycle")
	}
}

func TestAutomaticReportingAndDiagnostics(t *testing.T) {
	list := []adb.Device{{Serial: "NEWPHONE", State: "device"}, {Serial: "PENDING", State: "unauthorized"}, {Serial: "OFFLINE", State: "offline"}, {Serial: "EXCLUDED", State: "device"}}
	c := &Controller{Dir: t.TempDir(), Seen: list, Local: Local{Aliases: map[string]string{"EXCLUDED": "TEST_skip"}}}
	r := Reporter{trace: c.trace, Scan: func(context.Context) ([]adb.Device, error) { return list, nil }, Send: func(_ context.Context, b map[string]any) (erp.Result, error) {
		devices := b["devices"].([]map[string]any)
		if len(devices) != 1 || devices[0]["deviceSerial"] != "NEWPHONE" || devices[0]["remoteAllowed"] != false {
			t.Fatal(devices)
		}
		return erp.Result{Status: 200}, nil
	}}
	if err := r.Step(t.Context(), time.Now(), c.Local); err != nil || c.managedCount() != 1 || c.Local.Managed["NEWPHONE"] {
		t.Fatal(err)
	}
	r.result("配置拉取", erp.Result{Status: 404, Code: "POLICY_UNAVAILABLE"}, errors.New("TEST_SECRET"), time.Now())
	r.result("配置回执", erp.Result{Status: 503, Code: "TEST_SECRET"}, errors.New("TEST_SECRET"), time.Now())
	logs, err := c.diagnostics("logs")
	if err != nil || len(logs.([]string)) < 4 {
		t.Fatal(logs, err)
	}
	out, err := c.diagnostics("diagnose")
	if err != nil {
		t.Fatal(err)
	}
	raw, err := os.ReadFile(out.(map[string]string)["file"])
	if err != nil {
		t.Fatal(err)
	}
	for _, s := range []string{"HTTP 404", "POLICY_UNAVAILABLE", "下次重试", "HTTP 503", "心跳上报", "计划上报 1 台"} {
		if !strings.Contains(string(raw), s) {
			t.Fatal(string(raw))
		}
	}
	for _, s := range []string{"TEST_SECRET", "NEWPHONE", "EXCLUDED"} {
		if strings.Contains(string(raw), s) {
			t.Fatal("sensitive information")
		}
	}
}

func TestExplicitDevicesTakePriority(t *testing.T) {
	cfg := Local{Managed: map[string]bool{}}
	list := []adb.Device{{Serial: "TESTextra", State: "device"}}
	for i := 0; i < 200; i++ {
		serial := fmt.Sprintf("TESTphone%03d", i)
		cfg.Managed[serial] = true
		list = append(list, adb.Device{Serial: serial, State: "device"})
	}
	selected, skipped := cfg.reporting(list)
	if len(selected) != 200 || skipped != 1 || !selected["TESTphone199"] {
		t.Fatal("existing phones displaced")
	}
	if _, ok := selected["TESTextra"]; ok {
		t.Fatal("exceeded ERP capacity")
	}
}

func TestSyncFailureRecovery(t *testing.T) {
	r := Reporter{}
	err := errors.New("TEST_private")
	r.result("配置拉取", erp.Result{Status: 404, Code: "POLICY_UNAVAILABLE"}, err, time.Now())
	r.result("心跳上报", erp.Result{}, errors.New("ERP_NETWORK"), time.Now())
	if r.syncError() != "配置拉取 · 策略不可用" {
		t.Fatal(r.syncError())
	}
	r.result("配置拉取", erp.Result{Status: 200}, nil, time.Time{})
	if r.syncError() != "心跳上报 · 网络连接失败" {
		t.Fatal(r.syncError())
	}
	r.result("心跳上报", erp.Result{Status: 200}, nil, time.Time{})
	if r.syncError() != "" {
		t.Fatal(r.syncError())
	}
	r.result("配置回执", erp.Result{Status: 503}, err, time.Now())
	if r.syncError() != "配置回执 · HTTP 503" {
		t.Fatal(r.syncError())
	}
}
