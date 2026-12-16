package enroll

import (
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"testing"
	"time"
)

func TestReviewReplay(t *testing.T) {
	old := time.Now().Add(-6 * time.Minute).UTC()
	first := ""
	srv := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		var msg map[string]string
		json.NewDecoder(r.Body).Decode(&msg)
		if first == "" {
			first = msg["requestId"]
		}
		ts := time.Now().UTC()
		if msg["requestId"] == first {
			ts = old
		}
		json.NewEncoder(w).Encode(map[string]any{"epoch": 1, "serverTime": ts})
	}))
	defer srv.Close()
	m := New(t.TempDir(), srv.Client())
	m.id = identity{Base: srv.URL, AgentID: ID(), Installation: ID(), Token: token()}
	for i := 0; i < 3; i++ {
		err := m.Boot(t.Context())
		if err != nil || m.Epoch != 1 {
			t.Fatal(err)
		}
	}
	n := New(m.dir, srv.Client())
	n.id = m.id
	t.Log("after manager restart", n.Boot(t.Context()), "epoch", n.Epoch)
}
