package channel

import (
	"context"
	"errors"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"os"
	"reflect"
	"sync/atomic"
	"syscall"
	"testing"
	"time"

	"github.com/brakchen/tts-erp/tools/device_bridge/internal/control"
	"github.com/gorilla/websocket"
)

func TestNetworkReadError(t *testing.T) {
	writeTimeout := &net.OpError{Op: "write", Err: os.ErrDeadlineExceeded}
	if pingLockTimeout(writeTimeout) || !networkWriteError(writeTimeout) {
		t.Fatal("real socket write timeout was suppressed")
	}
	for _, err := range []error{
		&net.OpError{Op: "read", Err: syscall.ECONNRESET},
		&net.OpError{Op: "read", Err: os.ErrDeadlineExceeded},
		io.ErrUnexpectedEOF,
		&websocket.CloseError{Code: 1006, Text: io.ErrUnexpectedEOF.Error()},
	} {
		if !networkReadError(err) {
			t.Errorf("expected transport error for %v", err)
		}
	}
	for _, err := range []error{
		nil, invalid, context.Canceled, net.ErrClosed, io.EOF, websocket.ErrCloseSent, websocket.ErrReadLimit,
		errors.New("unexpected EOF"),
		&net.OpError{Op: "write", Err: syscall.ECONNRESET},
		&websocket.CloseError{Code: 1006, Text: websocket.ErrReadLimit.Error()},
		&websocket.CloseError{Code: 1000, Text: io.ErrUnexpectedEOF.Error()},
		&websocket.CloseError{Code: 1001},
		&websocket.CloseError{Code: 4003},
	} {
		if networkReadError(err) {
			t.Errorf("unexpected recovery for %v", err)
		}
	}
}

func TestIdlePingAndUnexpectedStreamEOF(t *testing.T) {
	const sid = "00000000-0000-4000-8000-000000000001"
	const stream = "00000000-0000-4000-8000-000000000002"
	const channel = "00000000-0000-4000-8000-000000000003"
	ctx, cancel := context.WithTimeout(t.Context(), 14*time.Second)
	defer cancel()
	p := &phone{done: make(chan struct{}), input: make(chan control.Identity, 1)}
	stage := make(chan string, 3)
	var recovered atomic.Bool
	server := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Header.Get("Authorization") != "Bearer TEST" {
			t.Error("missing authorization")
			return
		}
		u := websocket.Upgrader{}
		ws, err := u.Upgrade(w, r, nil)
		if err != nil {
			t.Error(err)
			return
		}
		defer ws.Close()
		ws.SetReadDeadline(time.Now().Add(12 * time.Second))
		var msg map[string]any
		if ws.ReadJSON(&msg) != nil {
			t.Error("handshake")
			return
		}
		if msg["type"] == "hello" {
			send(ws, map[string]any{"type": "ready", "epoch": 1, "channelId": channel})
			send(ws, openRequest{Type: "open", SID: sid, StreamID: stream, ChannelID: channel, Serial: "TEST01", Epoch: 1, Generation: 1, RouteGeneration: 1, LeaseUntil: time.Now().Add(time.Minute)})
			var closeMsg map[string]string
			want := map[string]string{"type": "close", "sid": sid, "streamId": stream, "reason": "network"}
			if ws.ReadJSON(&closeMsg) != nil || !reflect.DeepEqual(closeMsg, want) {
				t.Error("missing precise close notification")
				return
			}
			select {
			case got := <-stage:
				if got != "stream.receive" {
					t.Errorf("stage %s", got)
					return
				}
			case <-ctx.Done():
				t.Error("receive stage missing")
				return
			}
			recovered.Store(true)
			return
		}
		if msg["type"] != "bind" || ws.ReadJSON(&msg) != nil || msg["type"] != "meta" {
			t.Error("bind")
			return
		}
		if !pingLockTimeout(ws.WriteControl(websocket.PingMessage, nil, time.Now().Add(-time.Second))) {
			t.Error("gorilla local timeout misclassified")
		}
		if kind, _, err := ws.ReadMessage(); err != nil || kind != websocket.BinaryMessage {
			t.Error("first frame")
			return
		}
		// No more video writes. Withhold pong, ensure input remains live,
		// then drop the stream TCP connection without a WS close frame.
		stop := errors.New("end idle test")
		ws.SetPingHandler(func(string) error {
			if send(ws, map[string]any{"type": "key", "key": "home", "seq": 1}) != nil {
				t.Error("input after ping")
				return stop
			}
			select {
			case <-p.input:
			case <-ctx.Done():
				t.Error("missed input")
			}
			return stop
		})
		if _, _, err := ws.ReadMessage(); !errors.Is(err, stop) {
			t.Error("expected control ping only")
		}
	}))
	defer server.Close()
	c := Client{Base: server.URL, Epoch: 1, TLS: server.Client().Transport.(*http.Transport).TLSClientConfig,
		Authorization: func() string { return "Bearer TEST" }, State: func(string) {},
		Start:   func(context.Context, control.Identity, string, time.Time) (Device, error) { return p, nil },
		Failure: func(s string, _ ...int) { stage <- s },
	}
	c.connect(ctx)
	if !recovered.Load() {
		t.Fatal("network report missing")
	}
	select {
	case <-p.done:
	case <-ctx.Done():
		t.Fatal("stream not released")
	}
	if len(stage) > 0 {
		t.Fatal("duplicate failure")
	}
}

func TestNoRecoveryForTerminalOrLocalStop(t *testing.T) {
	for _, tc := range []string{"normal", "revoked", "invalid", "oversized", "bad lease", "manual", "cancel"} {
		t.Run(tc, func(t *testing.T) {
			ctx, cancel := context.WithTimeout(t.Context(), 4*time.Second)
			defer cancel()
			p := &phone{done: make(chan struct{})}
			var reports atomic.Int32
			server := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				u := websocket.Upgrader{}
				ws, err := u.Upgrade(w, r, nil)
				if err != nil {
					t.Error(err)
					return
				}
				defer ws.Close()
				ws.SetReadDeadline(time.Now().Add(3 * time.Second))
				var msg map[string]any
				if ws.ReadJSON(&msg) != nil || msg["type"] != "bind" || ws.ReadJSON(&msg) != nil || msg["type"] != "meta" {
					t.Error("bind")
					return
				}
				if _, _, err := ws.ReadMessage(); err != nil {
					t.Error("frame")
					return
				}
				switch tc {
				case "normal", "revoked":
					code := 1000
					if tc == "revoked" {
						code = 4003
					}
					ws.WriteControl(websocket.CloseMessage, websocket.FormatCloseMessage(code, "closed"), time.Now().Add(time.Second))
				case "oversized":
					ws.WriteMessage(websocket.TextMessage, make([]byte, 8193))
				case "invalid":
					ws.WriteMessage(websocket.TextMessage, []byte("{"))
				case "bad lease":
					send(ws, map[string]any{"type": "lease", "unexpected": true})
				case "manual":
					p.Close()
				case "cancel":
					cancel()
				}
				<-p.done
			}))
			defer server.Close()
			c := Client{Base: server.URL, Epoch: 1, TLS: server.Client().Transport.(*http.Transport).TLSClientConfig,
				Authorization: func() string { return "Bearer TEST" },
				Start:         func(context.Context, control.Identity, string, time.Time) (Device, error) { return p, nil },
				network:       func(openRequest, func() bool) { reports.Add(1) },
				Failure: func(stage string, _ ...int) {
					if stage == "stream.receive" || stage == "stream.keepalive" {
						reports.Add(1)
					}
				},
			}
			c.stream(ctx, openRequest{LeaseUntil: time.Now().Add(time.Minute)})
			if reports.Load() != 0 || ctx.Err() == context.DeadlineExceeded {
				t.Fatal("false network recovery or stuck cleanup")
			}
		})
	}
}
