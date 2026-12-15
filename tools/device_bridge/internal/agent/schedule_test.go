package agent

import (
	"context"
	"encoding/json"
	"fmt"
	"github.com/brakchen/tts-erp/tools/device_bridge/internal/adb"
	"github.com/brakchen/tts-erp/tools/device_bridge/internal/erp"
	"testing"
	"time"
)

func TestReviewStarve(t *testing.T) {
	start := time.Now()
	v := 0
	r := Reporter{Interval: 30 * time.Second, Scan: func(context.Context) ([]adb.Device, error) {
		return []adb.Device{{Serial: "TESTUSB01", State: "device"}}, nil
	}, Send: func(context.Context, map[string]any) (erp.Result, error) { return erp.Result{Status: 200}, nil }}
	do := func(ctx context.Context, path, etag string, in, out any) (erp.Result, error) {
		if path == "/me/config-acks" {
			return erp.Result{Status: 200}, json.Unmarshal([]byte(fmt.Sprintf("{\"receivedAt\":%q,\"targetVersion\":%d}", start.Format(time.RFC3339), v)), out)
		}
		v++
		raw := fmt.Sprintf("{\"items\":{\"device.agent.v1\":{\"version\":%d,\"payload\":{\"presenceSeconds\":30,\"pollSeconds\":%d,\"remoteAllowed\":true}}}}", v, 60+v%2)
		return erp.Result{Status: 200, ETag: fmt.Sprint(v)}, json.Unmarshal([]byte(raw), out)
	}
	w := NewDelivery(t.TempDir(), "https://example.invalid", "review", do, &r)
	for i := 0; i <= 100; i++ {
		now := start.Add(time.Duration(i) * time.Second)
		if i%20 == 0 {
			w.Trigger()
		}
		if err := w.Step(t.Context(), now); err != nil {
			t.Fatal(err)
		}
		if err := r.Step(t.Context(), now, Local{Managed: map[string]bool{"TESTUSB01": true}}); err != nil {
			t.Fatal(err)
		}
		if now.Sub(r.LastReport) >= 30*time.Second {
			t.Fatal(i, r.Seq)
		}
		if i%20 == 0 {
			t.Log("elapsed", i, "version", r.Applied, "ack", w.cache.LastAck.Target, "heartbeats", r.Seq, "last age", now.Sub(r.LastReport), "next at", r.Next.Sub(start))
		}
	}
}
