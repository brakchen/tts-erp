package agentconfig

import (
	"context"
	"errors"
	"fmt"
	"github.com/brakchen/tts-erp/tools/device_bridge/internal/erp"
	"net/http"
	"net/http/httptest"
	"sync"
	"testing"
	"time"
)

func TestPull(t *testing.T) {
	type step struct {
		status           int
		want, send       string
		version, seconds int
		reject, bad      bool
	}
	steps := []step{
		{304, "", "", 0, 0, false, false},
		{200, "", "a", 1, 30, false, false},
		{304, "a", "a", 0, 0, false, false},
		{200, "a", "b", 1, 30, false, false},
		{200, "b", "c", 2, 80, false, true},
		{200, "b", "c", 2, 15, true, true},
		{200, "b", "c", 2, 15, false, false},
		{200, "c", "d", 1, 30, false, true},
		{200, "c", "d", 2, 20, false, true},
		{200, "c", "d", 0, 0, false, true},
		{403, "c", "", 0, 0, false, true},
		{429, "", "", 0, 0, false, true},
	}
	idx := 0
	s := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		x := steps[idx]
		idx++
		if r.URL.Path != "/tts/v2/device-agents/me/config" || r.Method != "GET" || r.Header.Get("Authorization") != "Bearer TEST_token" || r.Header.Get("If-None-Match") != x.want {
			t.Error("request mismatch", idx)
		}
		w.Header().Set("ETag", x.send)
		w.Header().Set("Retry-After", "12")
		w.WriteHeader(x.status)
		if x.status == 200 {
			if x.version == 0 {
				fmt.Fprint(w, `{"items":{}}`)
				return
			}
			fmt.Fprintf(w, `{"items":{"other.item":{},"device.agent.v1":{"version":%d,"payload":{"presenceSeconds":%d,"pollSeconds":60,"remoteAllowed":false}}}}`, x.version, x.seconds)
		}
	}))
	defer s.Close()
	p := Poller{Do: func(ctx context.Context, path, etag string, in, out any) (erp.Result, error) {
		return erp.Do(ctx, s.Client(), s.URL+"/tts/", path, "TEST_token", etag, in, out)
	}}
	count := 0
	for _, x := range steps[1:] {
		res, err := p.Pull(t.Context(), func(rev Revision, tag string) error {
			if x.reject {
				return errors.New("disk")
			}
			count++
			return nil
		})
		if (err != nil) != x.bad {
			t.Fatal(x, err)
		}
		if x.status == 429 && res.RetryAfter != 12*time.Second {
			t.Fatal(res)
		}
	}
	if count != 2 || p.Current.Version != 2 {
		t.Fatal(count, p.Current)
	}
}
func TestMerge(t *testing.T) {
	w := NewWorker(nil)
	var g sync.WaitGroup
	for range 100 {
		g.Add(1)
		go func() { defer g.Done(); w.Trigger() }()
	}
	g.Wait()
	if len(w.Wake) != 1 {
		t.Fatal("not merged")
	}
}
