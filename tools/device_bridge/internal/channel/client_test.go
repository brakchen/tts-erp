package channel

import (
	"context"
	"crypto/tls"
	"errors"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"sync/atomic"
	"testing"
	"time"

	"github.com/gorilla/websocket"
)

func TestStreamHandshakeRetriesOnlyBeforeBind(t *testing.T) {
	for _, tc := range []struct {
		name, path     string
		failures, want int32
	}{
		{"transient", "stream", 1, 2},
		{"persistent", "stream", 2, 2},
		{"control uses outer reconnect", "channel", 1, 1},
	} {
		t.Run(tc.name, func(t *testing.T) {
			var calls atomic.Int32
			s := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				if calls.Add(1) <= tc.failures {
					// Simulate a broken connection before the upgrade response.
					conn, _, err := w.(http.Hijacker).Hijack()
					if err != nil {
						t.Error(err)
						return
					}
					conn.Close()
					return
				}
				upgrader := websocket.Upgrader{}
				ws, err := upgrader.Upgrade(w, r, nil)
				if err != nil {
					t.Error(err)
					return
				}
				ws.Close()
			}))
			defer s.Close()
			c := Client{Base: s.URL, Epoch: 1, TLS: s.Client().Transport.(*http.Transport).TLSClientConfig, Authorization: func() string { return "Bearer TEST" }}
			ws, err := c.dial(t.Context(), tc.path)
			if ws != nil {
				ws.Close()
			}
			if (err == nil) != (tc.failures < tc.want) || calls.Load() != tc.want {
				t.Fatalf("calls %d, err %v", calls.Load(), err)
			}
		})
	}
}

func TestRetryableHandshake(t *testing.T) {
	for _, e := range []error{io.EOF, io.ErrUnexpectedEOF, context.DeadlineExceeded, &net.DNSError{IsTemporary: true}} {
		if !retryableHandshake(e) {
			t.Errorf("expected transient error: %T", e)
		}
	}
	for _, e := range []error{nil, errors.New("failure"), context.Canceled, websocket.ErrBadHandshake, &tls.CertificateVerificationError{Err: io.EOF}, &net.DNSError{IsNotFound: true}} {
		if retryableHandshake(e) {
			t.Errorf("expected terminal error: %T", e)
		}
	}
}

func TestReconnect(t *testing.T) {
	ctx, cancel := context.WithTimeout(t.Context(), 8*time.Second)
	defer cancel()
	var calls, tips atomic.Int32
	const id = "00000000-0000-4000-8000-000000000001"
	server := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path != "/tts/v2/device-agents/me/channel" || r.Header.Get("Authorization") != "Bearer TEST" || r.URL.RawQuery != "" {
			t.Error("handshake")
			return
		}
		u := websocket.Upgrader{}
		ws, e := u.Upgrade(w, r, nil)
		if e != nil {
			return
		}
		defer ws.Close()
		var hello struct {
			Type            string
			Protocol, Epoch int
		}
		if ws.ReadJSON(&hello) != nil || hello.Type != "hello" || hello.Protocol != 1 || hello.Epoch != 7 {
			t.Error("hello")
			return
		}
		calls.Add(1)
		send(ws, map[string]any{"type": "ready", "epoch": 7, "channelId": id})
		send(ws, map[string]string{"type": "configChanged"})
	}))
	defer server.Close()
	var states []string
	client := Client{Base: server.URL + "/tts", Epoch: 7, TLS: server.Client().Transport.(*http.Transport).TLSClientConfig, Authorization: func() string { return "Bearer TEST" }, Changed: func() { tips.Add(1) }, State: func(value string) {
		states = append(states, value)
		if len(states) == 4 {
			cancel()
		}
	}}
	client.Run(ctx)
	if calls.Load() != 2 || tips.Load() != 2 || len(states) != 4 || states[0] != id || states[1] != "" || states[2] != id || states[3] != "" {
		t.Fatal(states)
	}
}

func TestHandshakeDiagnosticIsBounded(t *testing.T) {
	var requests atomic.Int32
	s := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		requests.Add(1)
		http.Error(w, "PRIVATE", http.StatusForbidden)
	}))
	defer s.Close()
	count := 0
	c := Client{Base: s.URL, Epoch: 2, TLS: s.Client().Transport.(*http.Transport).TLSClientConfig, Authorization: func() string { return "Bearer PRIVATE" }}
	for _, suffix := range []string{"channel", "stream"} {
		c.Failure = func(stage string, status ...int) {
			count++
			if stage != suffix+".http" || len(status) != 1 || status[0] != 403 {
				t.Fatal(stage, status)
			}
		}
		if _, err := c.dial(t.Context(), suffix); err != invalid {
			t.Fatal(err)
		}
	}
	ctx, cancel := context.WithCancel(t.Context())
	cancel()
	c.failed(ctx, "channel.timeout")
	if count != 2 || requests.Load() != 2 {
		t.Fatal(count, requests.Load())
	}
}
