package channel

import (
	"context"
	"encoding/json"
	"net"
	"net/http"
	"net/http/httptest"
	"testing"
	"time"

	"github.com/brakchen/tts-erp/tools/device_bridge/internal/control"
	"github.com/gorilla/websocket"
)

func TestTapMetadataIndependentOfDirectVideo(t *testing.T) {
	for _, direct := range []bool{true, false} {
		for _, taps := range []bool{true, false} {
			p := videoPath{atomicTap: taps}
			if direct {
				p.local = net.IPv4(192, 168, 1, 10)
			}
			for _, version := range []uint64{1, 2} {
				data, err := json.Marshal(p.display(&control.Meta{Type: "meta", DisplayVersion: version}))
				var msg map[string]any
				if err != nil || json.Unmarshal(data, &msg) != nil {
					t.Fatal("bad meta")
				}
				if (msg["directVideo"] == "rtc-v1") != (direct && version == 1) || (msg["atomicTap"] == "tap-v1") != taps {
					t.Fatal("incorrect capabilities", msg)
				}
				if !taps && msg["atomicTap"] != nil {
					t.Fatal("legacy capability leak")
				}
			}
		}
	}
}

type tapPhone struct {
	*phone
	used chan bool
}

func (p *tapPhone) InputWithTap(control.Identity, []byte) error { p.used <- true; return nil }
func (p *tapPhone) Input(control.Identity, []byte) error        { p.used <- false; return control.ErrInput }

func TestChannelNegotiatesAtomicTap(t *testing.T) {
	const uid = "00000000-0000-4000-8000-000000000001"
	for _, capability := range []string{"", "tap-v1", "tap-v2"} {
		t.Run("capability_"+capability, func(t *testing.T) {
			ctx, cancel := context.WithTimeout(t.Context(), 5*time.Second)
			defer cancel()
			p := &tapPhone{phone: &phone{done: make(chan struct{})}, used: make(chan bool, 1)}
			want := capability == "tap-v1"
			server := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				u := websocket.Upgrader{}
				ws, err := u.Upgrade(w, r, nil)
				if err != nil {
					t.Error(err)
					return
				}
				defer ws.Close()
				ws.SetReadDeadline(time.Now().Add(4 * time.Second))
				var msg map[string]any
				if ws.ReadJSON(&msg) != nil {
					t.Error("handshake")
					return
				}
				if msg["type"] == "hello" {
					ready := map[string]any{"type": "ready", "channelId": uid, "epoch": 1}
					if capability != "" {
						ready["atomicTap"] = capability
					}
					send(ws, ready)
					send(ws, openRequest{Type: "open", SID: uid, StreamID: uid, ChannelID: uid, Serial: "TEST01", Epoch: 1, Generation: 1, RouteGeneration: 1, LeaseUntil: time.Now().Add(time.Minute)})
					<-ctx.Done()
					return
				}
				if msg["type"] != "bind" || ws.ReadJSON(&msg) != nil || msg["type"] != "meta" || (msg["atomicTap"] == "tap-v1") != want {
					t.Error("wrong stream metadata")
					cancel()
					return
				}
				send(ws, map[string]any{"type": "touch", "phase": "tap", "x": 0.1, "y": 0.2, "displayVersion": 1, "seq": 1})
				select {
				case used := <-p.used:
					if used != want {
						t.Error("wrong input mode")
					}
					cancel()
				case <-ctx.Done():
					t.Error("missing input")
				}
			}))
			defer server.Close()
			c := Client{Base: server.URL, Epoch: 1, TLS: server.Client().Transport.(*http.Transport).TLSClientConfig,
				Authorization: func() string { return "Bearer TEST" }, State: func(string) {},
				Start: func(context.Context, control.Identity, string, time.Time) (Device, error) { return p, nil },
			}
			c.connect(ctx)
			if ctx.Err() != context.Canceled {
				t.Fatal("channel handshake failed")
			}
		})
	}
}
