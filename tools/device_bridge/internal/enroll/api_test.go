package enroll

import (
	"encoding/json"
	"github.com/brakchen/tts-erp/tools/device_bridge/internal/credential"
	"net/http"
	"net/http/httptest"
	"os"
	"strings"
	"testing"
	"time"
)

func TestRegistrationPermissionErrors(t *testing.T) {
	for _, tc := range []struct{ body, want string }{
		{`{"detail":"requires readwrite"}`, "READWRITE_TOKEN_REQUIRED"},
		{`{"detail":{"code":"SHOP_DENIED"}}`, "SHOP_DENIED"},
	} {
		server := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			w.WriteHeader(http.StatusForbidden)
			_, _ = w.Write([]byte(tc.body))
		}))
		defer server.Close()
		err := exchange(t.Context(), server.Client(), server.URL, "TEST_token", struct{}{}, nil)
		if err == nil || err.Error() != tc.want {
			t.Fatalf("got %v, want %s", err, tc.want)
		}
	}
}

func TestRegisterERP(t *testing.T) {
	key := "TEST_ERP_API_SECRET"
	dir := t.TempDir()
	if err := os.Chmod(dir, 0700); err != nil {
		t.Fatal(err)
	}
	first := ""
	node := ID()
	server := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Header.Get("Authorization") != "Bearer "+key {
			t.Error("auth")
		}
		if r.Method != "POST" || !strings.HasSuffix(r.URL.Path, "/register") {
			t.Error("unexpected registration request")
		}
		var data map[string]any
		json.NewDecoder(r.Body).Decode(&data)
		if data["shopPks"] != nil || data["code"] != nil || data["tokenHash"] == key {
			t.Error("unexpected payload")
		}
		raw, _ := json.Marshal(data)
		if first == "" {
			first = string(raw)
			w.WriteHeader(503)
			return
		}
		if first != string(raw) {
			t.Error("unstable replay")
		}
		w.WriteHeader(201)
		json.NewEncoder(w).Encode(map[string]any{"agentId": node, "displayName": "TEST", "credentialExpiresAt": time.Now().UTC().Add(90 * 24 * time.Hour)})
	}))
	defer server.Close()
	m := New(dir, server.Client())
	var err error
	for i := 0; i < 2; i++ {
		err = New(dir, server.Client()).Register(t.Context(), server.URL, key, "TEST")
		if (i == 0) != (err != nil) {
			t.Fatal(i, err)
		}
		var stored map[string]any
		if err = credential.Load(dir, file, &stored); err != nil {
			t.Fatal(err)
		}
		raw, _ := json.Marshal(stored)
		if strings.Contains(string(raw), key) {
			t.Fatal("ERP key persisted")
		}
	}
	if m.Resume(t.Context()) != nil || m.AgentID() != node {
		t.Fatal("resume")
	}
	if m.Register(t.Context(), server.URL, key, "TEST") == nil {
		t.Fatal("replace")
	}
}
