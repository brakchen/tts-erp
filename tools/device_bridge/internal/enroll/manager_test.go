package enroll

import (
	"context"
	"encoding/json"
	"fmt"
	"github.com/brakchen/tts-erp/tools/device_bridge/internal/erp"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"testing"
	"time"
)

func TestRecover(t *testing.T) {
	dir := t.TempDir()
	if err := os.Chmod(dir, 0700); err != nil {
		t.Fatal(err)
	}
	var first map[string]string
	var mu sync.Mutex
	boots := map[string]int{}
	tokenHash := ""
	server := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		mu.Lock()
		defer mu.Unlock()
		var b map[string]string
		if r.Method == "POST" {
			json.NewDecoder(r.Body).Decode(&b)
		}
		switch r.URL.Path {
		case "/tts/v2/device-agents/enroll":
			if r.Header.Get("Authorization") != "" {
				t.Error("credential sent")
			}
			if first == nil {
				first = b
				w.WriteHeader(503)
				return
			}
			if first["requestId"] != b["requestId"] || first["installationId"] != b["installationId"] || first["tokenHash"] != b["tokenHash"] {
				t.Error("registration changed")
			}
			tokenHash = b["tokenHash"]
			w.WriteHeader(201)
			fmt.Fprintf(w, `{"agentId":"00000000-0000-4000-8000-000000000001","displayName":"TEST_host","credentialExpiresAt":%q}`, time.Now().Add(time.Hour).UTC().Format(time.RFC3339))
		case "/tts/v2/device-agents/me/boots":
			if Hash(strings.TrimPrefix(r.Header.Get("Authorization"), "Bearer ")) != tokenHash {
				w.WriteHeader(401)
				return
			}
			id := b["requestId"]
			if boots[id] == 0 {
				boots[id] = len(boots) + 1
			}
			fmt.Fprintf(w, `{"epoch":%d,"serverTime":%q}`, boots[id], time.Now().UTC().Format(time.RFC3339))
		case "/tts/v2/device-agents/me/credentials/rotate":
			tokenHash = b["newTokenHash"]
			w.WriteHeader(503)
		case "/tts/v2/device-agents/me/config":
			if Hash(strings.TrimPrefix(r.Header.Get("Authorization"), "Bearer ")) != tokenHash {
				w.WriteHeader(401)
				return
			}
			w.WriteHeader(404)
			fmt.Fprint(w, `{"detail":{"code":"POLICY_UNAVAILABLE"}}`)
		default:
			t.Error("bad prefix")
			w.WriteHeader(404)
		}
	}))
	defer server.Close()
	ctx := context.Background()
	m := New(dir, server.Client())
	if err := m.Pair(ctx, server.URL+"/tts", strings.Repeat("A", 32)); err == nil {
		t.Fatal("lost reply")
	}
	m = New(dir, server.Client())
	if err := m.Resume(ctx); err != nil {
		t.Fatal(err)
	}
	if err := m.Boot(ctx); err != nil || m.Epoch != 1 {
		t.Fatal(err)
	}
	if err := m.Rotate(ctx); err == nil {
		t.Fatal("lost rotation")
	}
	m = New(dir, server.Client())
	if err := m.Resume(ctx); err != nil {
		t.Fatal(err)
	}
	if err := m.Boot(ctx); err != nil || m.Epoch != 2 {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(dir, "identity.dat"), []byte("broken"), 0600); err != nil {
		t.Fatal(err)
	}
	if err := New(dir, server.Client()).Resume(ctx); err == nil {
		t.Fatal("invalid credential")
	}
}
func TestTransport(t *testing.T) {
	for _, url := range []string{"http://bad", "https://user@bad", "https://bad?q=1", "https://bad/../evil"} {
		if erp.ValidBase(url) {
			t.Fatal(url)
		}
	}
	s := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path == "/other" {
			t.Error("redirect followed")
		}
		http.Redirect(w, r, "/other", 302)
	}))
	defer s.Close()
	_, err := erp.Do(t.Context(), s.Client(), s.URL, "/me/config", "TEST_private", "", nil, nil)
	if err == nil || strings.Contains(err.Error(), "TEST_private") {
		t.Fatal("unsafe redirect")
	}
}
