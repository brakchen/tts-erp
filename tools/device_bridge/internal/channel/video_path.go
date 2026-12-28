package channel

import (
	"context"
	"net"
	"sync/atomic"

	"github.com/brakchen/tts-erp/tools/device_bridge/internal/control"
	"github.com/brakchen/tts-erp/tools/device_bridge/internal/direct"
)

type videoSender interface {
	Ready() bool
	Send([]byte) error
	Close()
}

// The WebSocket stays authoritative for input, authorization and lifetime.
// The optional peer has a single producer and only carries H.264 packets.
type videoPath struct {
	local                            net.IP
	atomicTap                        bool
	peer                             atomic.Pointer[direct.Peer]
	sender                           videoSender
	config                           []byte
	primed, active, retired, waitKey bool
}

func (p *videoPath) answer(ctx context.Context, offer string, sendAnswer func(string) bool) {
	peer, answer, err := direct.Accept(ctx, p.local, offer)
	if err != nil {
		return
	}
	if !sendAnswer(answer) {
		peer.Close()
		return
	}
	p.peer.Store(peer)
}

func (p *videoPath) close() {
	if peer := p.peer.Load(); peer != nil {
		peer.Close()
	}
}

func (p *videoPath) display(m *control.Meta) any {
	var direct, tap string
	if p.local != nil && m.DisplayVersion == 1 {
		direct = "rtc-v1"
	} else {
		// Rotation retires the peer but keeps negotiated WSS input features.
		p.retired, p.active, p.waitKey = true, false, false
		p.config = nil
	}
	if p.atomicTap {
		tap = "tap-v1"
	}
	if direct == "" && tap == "" {
		return m
	}
	return struct {
		*control.Meta
		DirectVideo string `json:"directVideo,omitempty"`
		AtomicTap   string `json:"atomicTap,omitempty"`
	}{m, direct, tap}
}

// route reports whether this packet should be withheld from the relay.
// The initial config + IDR always go over WSS, even on a very fast LAN.
func (p *videoPath) route(frame []byte) bool {
	if p.retired || p.local == nil {
		return false
	}
	if frame[0] == 1 {
		p.config = frame
		return false
	}
	if !p.primed {
		p.primed = frame[0] == 2
		return false
	}
	if p.waitKey {
		if frame[0] != 2 {
			return true
		}
		p.retired = true
		return false
	}
	if !p.active {
		if frame[0] != 2 || p.config == nil {
			return false
		}
		if p.sender == nil {
			if peer := p.peer.Load(); peer != nil {
				p.sender = peer
			}
		}
		if p.sender == nil || !p.sender.Ready() {
			return false
		}
		if p.sender.Send(p.config) != nil {
			p.sender.Close()
			p.retired = true
			return false
		}
		p.active = true
	}
	if p.sender.Send(frame) == nil {
		return true
	}
	// Do not forward a delta that depends on an absent direct frame.
	p.sender.Close()
	p.active = false
	p.waitKey = frame[0] != 2
	p.retired = !p.waitKey
	return p.waitKey
}
