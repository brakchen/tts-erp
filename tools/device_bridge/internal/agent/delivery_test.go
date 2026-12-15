package agent

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"github.com/brakchen/tts-erp/tools/device_bridge/internal/adb"
	"github.com/brakchen/tts-erp/tools/device_bridge/internal/agentconfig"
	"github.com/brakchen/tts-erp/tools/device_bridge/internal/erp"
	"os"
	"testing"
	"time"
)

func privateTestDir(t *testing.T) string {
	t.Helper()
	dir := t.TempDir()
	if err := os.Chmod(dir, 0700); err != nil {
		t.Fatal(err)
	}
	return dir
}
func TestDelivery(t *testing.T) {
	dir := privateTestDir(t)
	ctx := t.Context()
	now := time.Now()
	version, seconds := 1, 30
	archive := false
	lost := false
	var times []int
	var acks []Receipt
	do := func(ctx context.Context, path, etag string, in, out any) (erp.Result, error) {
		if path == "/me/config-acks" {
			a := in.(Receipt)
			acks = append(acks, a)
			if lost {
				return erp.Result{}, errors.New("network")
			}
			return erp.Result{Status: 200}, json.Unmarshal([]byte(fmt.Sprintf(`{"targetVersion":%d,"receivedAt":"2026-12-15T01:00:00Z"}`, a.Target)), out)
		}
		if archive {
			return erp.Result{Status: 404}, errors.New("archive")
		}
		tag := fmt.Sprint(version)
		if etag == tag {
			return erp.Result{Status: 304, ETag: tag}, nil
		}
		return erp.Result{Status: 200, ETag: tag}, json.Unmarshal([]byte(fmt.Sprintf(`{"items":{"device.agent.v1":{"version":%d,"payload":{"presenceSeconds":%d,"pollSeconds":60,"remoteAllowed":true}}}}`, version, seconds)), out)
	}
	r := &Reporter{Epoch: 1, Interval: 30 * time.Second, Scan: func(context.Context) ([]adb.Device, error) { return nil, nil }}
	d := NewDelivery(dir, "https://test.invalid/tts", "TEST_node", do, r)
	tick := func(sec int, force bool) {
		instant := now.Add(time.Duration(sec) * time.Second)
		if force {
			d.Trigger()
		}
		if err := d.Step(ctx, instant); err != nil {
			t.Fatal(err)
		}
		r.Send = func(context.Context, map[string]any) (erp.Result, error) {
			times = append(times, sec)
			return erp.Result{}, nil
		}
		if err := r.Step(ctx, instant, Local{}); err != nil {
			t.Fatal(err)
		}
	}
	for i := 0; i <= 30; i++ {
		tick(i, false)
	}
	if !d.Remote() || r.Applied != 1 {
		t.Fatal("initial")
	}
	version = 2
	seconds = 15
	for i := 31; i <= 61; i++ {
		tick(i, i == 31)
	}
	if fmt.Sprint(times) != "[0 30 46 61]" {
		t.Fatal(times)
	}
	closed := 0
	d.Disconnect = func() { closed++ }
	version = 3
	seconds = 20
	save := d.Save
	d.Save = func(Cache) error { return errors.New("disk full") }
	tick(62, true)
	if d.Remote() || closed == 0 || r.Applied != 2 || d.ETag != "2" || acks[len(acks)-1].Result != "rejected" {
		t.Fatal("failure was not atomic")
	}
	d.Save = save
	d.Prepare = func(agentconfig.Revision) error { return errors.New("failed") }
	tick(66, true)
	if r.Applied != 2 || d.Remote() {
		t.Fatal("prepare")
	}
	d.Prepare = nil
	lost = true
	tick(72, true)
	if r.Applied != 3 || d.Remote() {
		t.Fatal("ack missing")
	}
	last := acks[len(acks)-1]
	d = NewDelivery(dir, "https://test.invalid/tts", "TEST_node", do, r)
	if d.Remote() || r.Interval != 20*time.Second {
		t.Fatal("restart")
	}
	lost = false
	tick(75, false)
	if acks[len(acks)-1].ID != last.ID || !d.Remote() {
		t.Fatal("retry")
	}
	d.Pause(true)
	if d.Remote() {
		t.Fatal("pause")
	}
	d.Pause(false)
	archive = true
	tick(80, true)
	if d.Remote() || d.ETag != "" {
		t.Fatal("archive")
	}
	other := NewDelivery(dir, "https://test.invalid/tts", "TEST_other", do, &Reporter{})
	if other.Current.Version != 0 {
		t.Fatal("cache leaked")
	}
}
func TestReviewReceipt(t *testing.T) {
	d := privateTestDir(t)
	do := func(ctx context.Context, path, etag string, in, out any) (erp.Result, error) {
		if path == "/me/config-acks" {
			return erp.Result{}, errors.New("simulated outage")
		}
		return erp.Result{Status: 200, ETag: "1"}, json.Unmarshal([]byte(`{"items":{"device.agent.v1":{"version":1,"payload":{"presenceSeconds":99,"pollSeconds":60,"remoteAllowed":true}}}}`), out)
	}
	w := NewDelivery(d, "https://example.invalid", "review", do, &Reporter{})
	if err := w.Step(t.Context(), time.Now()); err != nil {
		t.Fatal(err)
	}
	w2 := NewDelivery(d, "https://example.invalid", "review", do, &Reporter{})
	if len(w2.cache.Pending) != 1 || w2.cache.Pending[0].ID != w.cache.Pending[0].ID {
		t.Fatal("pending lost")
	}
}

func TestIntervalUpdatePreservesSession(t *testing.T) {
	r := &Reporter{}
	d := NewDelivery(privateTestDir(t), "https://example.invalid", "test", nil, r)
	d.verified = true
	d.Current = agentconfig.Revision{Version: 1, Payload: agentconfig.Policy{PresenceSeconds: 30, PollSeconds: 60, RemoteAllowed: true}}
	stops := 0
	d.Disconnect = func() { stops++ }
	rev := d.Current
	rev.Version++
	rev.Payload.PresenceSeconds = 15
	if err := d.apply(time.Now(), rev, "v2"); err != nil || stops != 0 || r.Interval != 15*time.Second || d.Remote() {
		t.Fatal(err, stops)
	}
	rev.Version++
	rev.Payload.RemoteAllowed = false
	if err := d.apply(time.Now(), rev, "v3"); err != nil || stops == 0 {
		t.Fatal("must stop")
	}
}
