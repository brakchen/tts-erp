package agent

import (
	"context"
	"encoding/json"
	"fmt"
	"github.com/brakchen/tts-erp/tools/device_bridge/internal/credential"
	"github.com/brakchen/tts-erp/tools/device_bridge/internal/enroll"
	"net/http"
	"net/http/httptest"
	"os"
	"strings"
	"testing"
	"time"
)

func TestConnectedPull(t *testing.T) {
	dir := t.TempDir()
	if err := os.Chmod(dir, 0700); err != nil {
		t.Fatal(err)
	}
	if err := credential.Save(dir, "local.dat", Local{Port: 1}); err != nil {
		t.Fatal(err)
	}
	ctx, cancel := context.WithTimeout(t.Context(), 5*time.Second)
	defer cancel()
	got := make(chan bool, 1)
	receipt := make(chan Receipt, 1)
	s := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch r.URL.Path {
		case "/tts/v2/device-agents/enroll":
			w.WriteHeader(201)
			fmt.Fprintf(w, `{"agentId":"00000000-0000-4000-8000-000000000001","displayName":"TEST_host","credentialExpiresAt":%q}`, time.Now().Add(60*24*time.Hour).UTC().Format(time.RFC3339))
		case "/tts/v2/device-agents/me/boots":
			fmt.Fprintf(w, `{"epoch":1,"serverTime":%q}`, time.Now().UTC().Format(time.RFC3339))
		case "/tts/v2/device-agents/me/config":
			got <- r.Method == "GET" && strings.HasPrefix(r.Header.Get("Authorization"), "Bearer ")
			w.Header().Set("ETag", `"TEST_1"`)
			fmt.Fprint(w, `{"items":{"device.agent.v1":{"version":1,"payload":{"presenceSeconds":15,"pollSeconds":60,"remoteAllowed":false}}}}`)
		case "/tts/v2/device-agents/me/heartbeat":
			var h struct{ AppliedVersion int64 }
			if json.NewDecoder(r.Body).Decode(&h) != nil || h.AppliedVersion != 1 {
				t.Error("heartbeat not applied")
			}
			cancel()
		case "/tts/v2/device-agents/me/config-acks":
			var a Receipt
			if json.NewDecoder(r.Body).Decode(&a) != nil || r.Method != "POST" {
				t.Error("ack")
			}
			receipt <- a
			fmt.Fprint(w, `{"targetVersion":1,"receivedAt":"2026-12-15T08:00:00Z"}`)
		default:
			t.Error("unexpected path")
			w.WriteHeader(404)
		}
	}))
	defer s.Close()
	m := enroll.New(dir, s.Client())
	if err := m.Pair(ctx, s.URL+"/tts", strings.Repeat("A", 32)); err != nil {
		t.Fatal(err)
	}
	if err := m.Boot(ctx); err != nil {
		t.Fatal(err)
	}
	var seq int64
	connected(ctx, dir, m, &seq)
	select {
	case ok := <-got:
		select {
		case a := <-receipt:
			if a.Applied != 1 || a.Target != 1 || a.Result != "applied" || a.ID == "" {
				t.Fatal("ack fields")
			}
		default:
			t.Fatal("no receipt")
		}
		if !ok || seq != 1 {
			t.Fatal("incorrect request")
		}
	default:
		t.Fatal("no pull")
	}
}
