package agent

import (
	"context"
	"encoding/json"
	"errors"
	"github.com/brakchen/tts-erp/tools/device_bridge/internal/adb"
	"github.com/brakchen/tts-erp/tools/device_bridge/internal/erp"
	"strings"
	"testing"
	"time"
)

func TestSnapshots(t *testing.T) {
	now := time.Now()
	cfg := Local{Managed: map[string]bool{"TESTPHONE01": true, "TESTPHONE02": false}}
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
