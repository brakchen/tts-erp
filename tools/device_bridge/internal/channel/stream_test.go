package channel

import (
	"context"
	"encoding/json"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"reflect"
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

type uploadPhone struct {
	*phone
	read func() (*control.Meta, []byte, error)
}

func (p *uploadPhone) Read() (*control.Meta, []byte, error) { return p.read() }

func TestNetworkWriteError(t *testing.T) {
	for _, err := range []error{context.DeadlineExceeded, io.ErrShortWrite, &net.OpError{Op: "write", Err: io.ErrClosedPipe}} {
		if !networkWriteError(err) {
			t.Errorf("expected network failure for %v", err)
		}
	}
	for _, err := range []error{nil, invalid, context.Canceled, websocket.ErrCloseSent, &websocket.CloseError{Code: 4003}, &net.OpError{Op: "write", Err: net.ErrClosed}} {
		if networkWriteError(err) {
			t.Errorf("unexpected network failure for %v", err)
		}
	}
}

func TestVideoWriteStallNotifiesControlChannelAfterRenewal(t *testing.T) {
	const sid = "00000000-0000-4000-8000-000000000001"
	const stream = "00000000-0000-4000-8000-000000000002"
	const channel = "00000000-0000-4000-8000-000000000003"
	ctx, cancel := context.WithTimeout(t.Context(), 10*time.Second)
	defer cancel()
	frame := make([]byte, control.MaxFrame)
	p := &uploadPhone{&phone{done: make(chan struct{})}, func() (*control.Meta, []byte, error) {
		return nil, frame, nil
	}}
	reply := make(chan map[string]string, 1)
	server := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Header.Get("Authorization") != "Bearer TEST" {
			t.Error("expected authenticated channel")
			return
		}
		u := websocket.Upgrader{}
		ws, err := u.Upgrade(w, r, nil)
		if err != nil {
			t.Error(err)
			return
		}
		defer ws.Close()
		ws.SetReadDeadline(time.Now().Add(9 * time.Second))
		var msg map[string]any
		if ws.ReadJSON(&msg) != nil {
			t.Error("missing handshake")
			return
		}
		if r.URL.Path == "/v2/device-agents/me/stream" {
			if msg["type"] != "bind" || msg["streamId"] != stream {
				t.Error("wrong bind")
				return
			}
			// Renew past the initial deadline, then leave the upload unread.
			send(ws, map[string]any{"type": "lease", "leaseUntil": time.Now().Add(time.Minute)})
			<-ctx.Done()
			return
		}
		if msg["type"] != "hello" {
			t.Error("wrong hello")
			return
		}
		send(ws, map[string]any{"type": "ready", "channelId": channel, "epoch": 1})
		send(ws, openRequest{Type: "open", SID: sid, StreamID: stream, ChannelID: channel, Serial: "TEST01", Epoch: 1, Generation: 1, RouteGeneration: 1, LeaseUntil: time.Now().Add(3 * time.Second)})
		var closeMsg map[string]string
		if ws.ReadJSON(&closeMsg) == nil {
			reply <- closeMsg
		}
	}))
	defer server.Close()
	c := Client{Base: server.URL, Epoch: 1, TLS: server.Client().Transport.(*http.Transport).TLSClientConfig, Authorization: func() string { return "Bearer TEST" }, State: func(string) {}, Start: func(context.Context, control.Identity, string, time.Time) (Device, error) { return p, nil }}
	start := time.Now()
	c.connect(ctx)
	cancel()
	select {
	case got := <-reply:
		want := map[string]string{"type": "close", "sid": sid, "streamId": stream, "reason": "network"}
		if !reflect.DeepEqual(got, want) || time.Since(start) < 3800*time.Millisecond {
			t.Fatalf("unexpected notification %v after %v", got, time.Since(start))
		}
	default:
		t.Fatal("missing network notification")
	}
}

func TestLocalVideoFailuresDoNotSignalNetwork(t *testing.T) {
	server := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		u := websocket.Upgrader{}
		ws, err := u.Upgrade(w, r, nil)
		if err != nil {
			t.Error(err)
			return
		}
		defer ws.Close()
		ws.SetReadDeadline(time.Now().Add(5 * time.Second))
		for {
			if _, _, err := ws.ReadMessage(); err != nil {
				return
			}
		}
	}))
	defer server.Close()
	for _, action := range []string{"local read", "oversized", "cancel", "device stopped"} {
		t.Run(action, func(t *testing.T) {
			ctx, cancel := context.WithTimeout(t.Context(), 3*time.Second)
			defer cancel()
			p := &uploadPhone{phone: &phone{done: make(chan struct{})}}
			p.read = func() (*control.Meta, []byte, error) {
				switch action {
				case "local read":
					return nil, nil, context.DeadlineExceeded
				case "oversized":
					return nil, make([]byte, control.MaxFrame+1), nil
				case "cancel":
					cancel()
				case "device stopped":
					p.Close()
				}
				return nil, make([]byte, control.MaxFrame), nil
			}
			c := Client{Base: server.URL, Epoch: 1, TLS: server.Client().Transport.(*http.Transport).TLSClientConfig,
				Authorization: func() string { return "Bearer TEST" },
				Start:         func(context.Context, control.Identity, string, time.Time) (Device, error) { return p, nil },
				denied:        func(openRequest) { t.Error("bind failed") },
				network:       func(openRequest, func() bool) { t.Error("false network report") },
			}
			c.stream(ctx, openRequest{LeaseUntil: time.Now().Add(time.Minute)})
		})
	}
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
