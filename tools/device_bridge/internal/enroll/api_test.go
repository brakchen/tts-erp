package enroll

import (
	"encoding/json"
	"github.com/brakchen/tts-erp/tools/device_bridge/internal/credential"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"
)

func TestRegisterERP(t *testing.T) {
	key := "TEST_ERP_API_SECRET"
	dir := t.TempDir()
	first := ""
	node := ID()
	server := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Header.Get("Authorization") != "Bearer "+key {
			t.Error("auth")
		}
		if strings.HasSuffix(r.URL.Path, "/shops") {
			json.NewEncoder(w).Encode(Shops{[]Shop{{7, "test"}}})
			return
		}
		var data map[string]any
		json.NewDecoder(r.Body).Decode(&data)
		if data["code"] != nil || data["tokenHash"] == key {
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
	shops, err := m.Shops(t.Context(), server.URL, key)
	if err != nil || len(shops.Items) != 1 {
		t.Fatal(err)
	}
	for i := 0; i < 2; i++ {
		err = New(dir, server.Client()).Register(t.Context(), server.URL, key, "TEST", []int64{7})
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
	if m.Register(t.Context(), server.URL, key, "TEST", []int64{7}) == nil {
		t.Fatal("replace")
	}
}
