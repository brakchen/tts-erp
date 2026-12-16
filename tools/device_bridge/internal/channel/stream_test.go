package channel

import (
	"context"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"sync"
	"testing"
	"time"

	"github.com/brakchen/tts-erp/tools/device_bridge/internal/control"
	"github.com/gorilla/websocket"
)

type phone struct {
	done  chan struct{}
	once  sync.Once
	sent  bool
	input chan control.Identity
}

func (p *phone) Close()                                      { p.once.Do(func() { close(p.done) }) }
func (p *phone) Done() <-chan struct{}                       { return p.done }
func (p *phone) Renew(control.Identity, time.Time) error     { return nil }
func (p *phone) Input(id control.Identity, raw []byte) error { p.input <- id; return nil }
func (p *phone) Read() (*control.Meta, []byte, error) {
	if p.sent {
		<-p.done
		return nil, nil, invalid
	}
	p.sent = true
	return &control.Meta{Type: "meta", DisplayVersion: 1}, []byte{1, 2, 3}, nil
}
func TestStream(t *testing.T) {
	ctx, cancel := context.WithTimeout(t.Context(), 5*time.Second)
	defer cancel()
	const uid = "00000000-0000-4000-8000-000000000001"
	p := &phone{done: make(chan struct{}), input: make(chan control.Identity, 1)}
	server := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		u := websocket.Upgrader{}
		ws, e := u.Upgrade(w, r, nil)
		if e != nil {
			return
		}
		defer ws.Close()
		ws.SetReadDeadline(time.Now().Add(3 * time.Second))
		var msg map[string]any
		if r.URL.Path != "/v2/device-agents/me/stream" || ws.ReadJSON(&msg) != nil || msg["streamId"] != uid || msg["type"] != "bind" {
			t.Error("bind")
			return
		}
		if ws.ReadJSON(&msg) != nil || msg["type"] != "meta" {
			t.Error("meta")
			return
		}
		if k, b, e := ws.ReadMessage(); e != nil || k != websocket.BinaryMessage || len(b) != 3 {
			t.Error("video")
			return
		}
		send(ws, map[string]any{"type": "key", "key": "home", "seq": 1})
	}))
	defer server.Close()
	c := Client{Base: server.URL, Epoch: 1, TLS: server.Client().Transport.(*http.Transport).TLSClientConfig, Authorization: func() string { return "Bearer TEST" }, Start: func(context.Context, control.Identity, string, time.Time) (Device, error) { return p, nil }}
	active := streams{active: map[string]running{}}
	defer active.stop()
	req := openRequest{Type: "open", SID: uid, StreamID: uid, ChannelID: uid, Serial: "TESTPHONE1", Epoch: 1, Generation: 1, RouteGeneration: 1, LeaseUntil: time.Now().Add(time.Minute)}
	b, _ := json.Marshal(req)
	if active.handle(ctx, c, "wrong", b) == nil || active.handle(ctx, c, uid, b) != nil {
		t.Fatal("identity")
	}
	select {
	case id := <-p.input:
		if id.Serial != "TESTPHONE1" {
			t.Fatal(id)
		}
	case <-ctx.Done():
		t.Fatal("input timeout")
	}
	select {
	case <-p.done:
	case <-ctx.Done():
		t.Fatal("cleanup")
	}
}
