package channel

import (
	"encoding/json"
	"io"
	"net"
	"testing"

	"github.com/brakchen/tts-erp/tools/device_bridge/internal/control"
)

type fakeVideoSender struct {
	ready, failed, closed bool
	packets               []byte
}

func (p *fakeVideoSender) Ready() bool { return p.ready }
func (p *fakeVideoSender) Send(b []byte) error {
	if p.failed {
		return io.ErrClosedPipe
	}
	p.packets = append(p.packets, b[0])
	return nil
}
func (p *fakeVideoSender) Close() { p.closed = true }

func TestVideoUpgradeAndRotation(t *testing.T) {
	meta := &control.Meta{Type: "meta", DisplayVersion: 1}
	f := &fakeVideoSender{ready: true}
	p := &videoPath{local: net.IPv4(192, 168, 1, 10), sender: f}
	data, err := json.Marshal(p.display(meta))
	var msg struct {
		DirectVideo, Type string
		DisplayVersion    int
	}
	if err != nil || json.Unmarshal(data, &msg) != nil || msg.DirectVideo != "rtc-v1" || msg.Type != "meta" || msg.DisplayVersion != 1 {
		t.Fatal("missing capability")
	}
	for _, typ := range []byte{1, 2, 3} {
		if p.route([]byte{typ}) {
			t.Fatal("initial relay required")
		}
	}
	if !p.route([]byte{2}) || !p.route([]byte{3}) || string(f.packets) != "\x01\x02\x03" {
		t.Fatal("not independently decodable")
	}
	meta.DisplayVersion++
	if p.display(meta) != meta || p.route([]byte{1}) || p.route([]byte{2}) || p.route([]byte{2}) {
		t.Fatal("direct after rotation")
	}
}

func TestDirectStopsOnlyAtDecodableBoundary(t *testing.T) {
	f := &fakeVideoSender{}
	p := &videoPath{local: net.IPv4(192, 168, 1, 10), sender: f}
	config, key, delta := []byte{1}, []byte{2}, []byte{3}
	if p.route(config) || p.route(key) || p.route(key) {
		t.Fatal("not ready")
	}
	f.ready = true
	if p.route(delta) || !p.route(key) {
		t.Fatal("switch must wait for IDR")
	}
	f.failed = true
	if !p.route(delta) || !f.closed || !p.route(delta) || p.route(key) || p.route(delta) {
		t.Fatal("fallback leaked a broken reference")
	}
	var legacy videoPath
	m := &control.Meta{DisplayVersion: 1}
	if legacy.display(m) != m || legacy.route(config) || legacy.route(key) {
		t.Fatal("legacy must stay on WSS")
	}
}
