package agent

import (
	"context"
	"errors"
	"net/http"
	"net/http/httptest"
	"testing"
	"time"
)

func TestLifetime(t *testing.T) {
	started := make(chan struct{})
	backend := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		close(started)
		<-r.Context().Done()
	}))
	defer backend.Close()
	ctx, cancel := context.WithCancel(t.Context())
	defer cancel()
	dir := t.TempDir()
	done := make(chan error, 1)
	go func() {
		done <- Run(ctx, dir, func(ctx context.Context) error {
			req, _ := http.NewRequestWithContext(ctx, "GET", backend.URL, nil)
			client := HTTPClient()
			client.Transport = backend.Client().Transport
			resp, err := client.Do(req)
			if resp != nil {
				resp.Body.Close()
			}
			return err
		})
	}()
	select {
	case <-started:
	case <-time.After(3 * time.Second):
		t.Fatal("not started")
	}
	if err := Run(ctx, dir, Wait); !errors.Is(err, ErrRunning) {
		t.Fatal(err)
	}
	cancel()
	select {
	case err := <-done:
		if err != nil {
			t.Fatal(err)
		}
	case <-time.After(time.Second):
		t.Fatal("request survived shutdown")
	}
	if err := Run(t.Context(), dir, func(context.Context) error { return nil }); err != nil {
		t.Fatal(err)
	}
}

func TestUnpaired(t *testing.T) {
	t.Setenv("TTS_ERP_DEVICE_BRIDGE_SECRET", "")
	ctx, cancel := context.WithCancel(t.Context())
	timer := time.AfterFunc(30*time.Millisecond, cancel)
	defer timer.Stop()
	if err := Run(ctx, t.TempDir(), Wait); err != nil || ctx.Err() == nil {
		t.Fatal("unpaired lifecycle", err)
	}
}
