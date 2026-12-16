package agent

import (
	"context"
	"encoding/json"
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"testing"
	"time"

	"github.com/brakchen/tts-erp/tools/device_bridge/internal/adb"
	"github.com/brakchen/tts-erp/tools/device_bridge/internal/erp"
)

// TestPolicyLoop is driven by tests/device_agents/test_policy_loop.py.
// TLS terminates in the test process. Only the synthetic ASGI transport crosses stdin.
func TestPolicyLoop(t *testing.T) {
	if os.Getenv("ASTRA_POLICY_LOOP") != "1" {
		t.Skip("requires isolated ERP")
	}
	in, out := json.NewDecoder(os.Stdin), json.NewEncoder(os.Stdout)
	server := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		b, _ := io.ReadAll(r.Body)
		out.Encode(map[string]string{"path": r.URL.Path, "etag": r.Header.Get("If-None-Match"), "body": string(b)})
		var reply struct {
			Status     int
			ETag, Body string
		}
		if in.Decode(&reply) != nil {
			w.WriteHeader(502)
			return
		}
		w.Header().Set("ETag", reply.ETag)
		w.Header().Set("Content-Type", "application/json")
		w.WriteHeader(reply.Status)
		io.WriteString(w, reply.Body)
	}))
	defer server.Close()
	offline := false
	do := func(ctx context.Context, path, etag string, body, result any) (erp.Result, error) {
		if offline {
			return erp.Result{}, io.ErrUnexpectedEOF
		}
		return erp.Do(ctx, server.Client(), server.URL, path, "", etag, body, result)
	}
	dir := t.TempDir()
	if err := os.Chmod(dir, 0700); err != nil {
		t.Fatal(err)
	}
	r := &Reporter{Interval: 30 * time.Second, Epoch: 1, Scan: func(context.Context) ([]adb.Device, error) { return nil, nil }}
	d := NewDelivery(dir, server.URL, "TEST", do, r)
	start := time.Now()
	var cmd struct {
		At      int
		Offline bool
	}
	for in.Decode(&cmd) == nil {
		offline = cmd.Offline
		now := start.Add(time.Duration(cmd.At) * time.Second)
		d.Trigger()
		if err := d.Step(t.Context(), now); err != nil {
			t.Fatal(err)
		}
		var sent []int
		for sec := 0; sec <= 60; sec++ {
			r.Send = func(context.Context, map[string]any) (erp.Result, error) {
				sent = append(sent, sec)
				return erp.Result{}, nil
			}
			if err := r.Step(t.Context(), now.Add(time.Duration(sec)*time.Second), Local{}); err != nil {
				t.Fatal(err)
			}
		}
		out.Encode(map[string]any{"version": r.Applied, "sent": sent, "remote": d.Remote(), "pending": len(d.cache.Pending)})
	}
}
