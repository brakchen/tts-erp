// Package direct provides a video-only LAN transport. Authorization,
// lease renewal and all input stay on the existing ERP connections.
package direct

import (
	"context"
	"errors"
	"io"
	"net"
	"strconv"
	"strings"
	"sync"
	"sync/atomic"
	"time"

	"github.com/pion/ice/v4"
	"github.com/pion/logging"
	"github.com/pion/sdp/v3"
	"github.com/pion/webrtc/v4"
)

const (
	label      = "erp-video-v1"
	maxPacket  = 4 << 20
	payload    = (16 << 10) - 1
	maxPending = 256 << 10
)

var unavailable = errors.New("DIRECT_VIDEO_UNAVAILABLE")

type Peer struct {
	ctx     context.Context
	cancel  context.CancelFunc
	done    chan struct{}
	channel atomic.Pointer[webrtc.DataChannel]
	writer  sync.Mutex
}

func private4(ip net.IP) bool { return ip.To4() != nil && ip.IsPrivate() }

// Accept only a single canonical high-port host candidate in the same
// private /16. Never resolve a host name or send to any local adapter.
func destination(local net.IP, value string) *net.UDPAddr {
	local = local.To4()
	fields := strings.Split(value, " ")
	if !private4(local) || len(fields) != 8 || fields[0] != "1" || fields[1] != "1" || fields[2] != "UDP" ||
		fields[3] != "2130706431" || fields[6] != "typ" || fields[7] != "host" {
		return nil
	}
	ip := net.ParseIP(fields[4]).To4()
	port, err := strconv.Atoi(fields[5])
	if err != nil || port < 32768 || port > 65535 || strconv.Itoa(port) != fields[5] ||
		!private4(ip) || ip.String() != fields[4] || ip[3] == 0 || ip[3] == 255 ||
		ip.Equal(local) || ip[0] != local[0] || ip[1] != local[1] {
		return nil
	}
	addrs, err := net.InterfaceAddrs()
	if err != nil {
		return nil
	}
	for _, addr := range addrs {
		if n, ok := addr.(*net.IPNet); ok && n.IP.Equal(ip) {
			return nil
		}
	}
	return &net.UDPAddr{IP: ip, Port: port}
}

func parseOffer(local net.IP, offer string) (*net.UDPAddr, bool) {
	var desc sdp.SessionDescription
	if len(offer) > 4096 || desc.UnmarshalString(offer) != nil || len(desc.MediaDescriptions) != 1 {
		return nil, false
	}
	m := desc.MediaDescriptions[0]
	if m.MediaName.String() != "application 9 UDP/DTLS/SCTP webrtc-datachannel" {
		return nil, false
	}
	var remote *net.UDPAddr
	for level, attributes := range [][]sdp.Attribute{desc.Attributes, m.Attributes} {
		for _, a := range attributes {
			switch strings.ToLower(strings.TrimSpace(a.Key)) {
			case "candidate":
				if level == 0 || remote != nil || a.Key != "candidate" {
					return nil, false
				}
				remote = destination(local, a.Value)
				if remote == nil {
					return nil, false
				}
			case "remote-candidates", "ice-lite":
				return nil, false
			}
		}
	}
	port, _ := m.Attribute("sctp-port")
	return remote, port == "5000"
}

// Pin both directions in the kernel. A peer-reflexive ICE candidate cannot
// cause a check to another address or another port.
type pinnedUDP struct{ net.Conn }

func (c pinnedUDP) ReadFrom(b []byte) (int, net.Addr, error) {
	n, err := c.Read(b)
	return n, c.RemoteAddr(), err
}

func (c pinnedUDP) WriteTo(b []byte, dst net.Addr) (int, error) {
	remote, ok := dst.(*net.UDPAddr)
	pinned := c.RemoteAddr().(*net.UDPAddr)
	if !ok || !pinned.IP.Equal(remote.IP) || pinned.Port != remote.Port {
		return 0, unavailable
	}
	return c.Write(b)
}

// Accept uses passive ICE-lite when no address is given. Otherwise ICE is
// restricted to the one authorized endpoint. local comes from the ERP socket.
func Accept(parent context.Context, local net.IP, offer string) (*Peer, string, error) {
	if parent.Err() != nil || !private4(local) {
		return nil, "", unavailable
	}
	ip := append(net.IP(nil), local.To4()...)
	remote, ok := parseOffer(ip, offer)
	if !ok {
		return nil, "", unavailable
	}
	return startPeer(parent, ip, remote, offer)
}

func startPeer(parent context.Context, ip net.IP, remote *net.UDPAddr, offer string) (*Peer, string, error) {
	var se webrtc.SettingEngine
	se.LoggerFactory = &logging.DefaultLoggerFactory{Writer: io.Discard}
	se.SetLite(remote == nil)
	se.SetNetworkTypes([]webrtc.NetworkType{webrtc.NetworkTypeUDP4})
	se.SetIPFilter(ip.Equal)
	se.SetRemoteIPFilter(private4)
	se.SetIncludeLoopbackCandidate(false)
	se.SetICEMulticastDNSMode(ice.MulticastDNSModeDisabled)
	se.SetSCTPMaxReceiveBufferSize(64 << 10)
	se.SetSCTPMaxMessageSize(16 << 10)
	var mux *ice.UDPMuxDefault
	if remote != nil {
		conn, err := net.DialUDP("udp4", &net.UDPAddr{IP: ip}, remote)
		if err != nil {
			return nil, "", unavailable
		}
		mux = ice.NewUDPMuxDefault(ice.UDPMuxParams{UDPConn: pinnedUDP{conn}, Logger: se.LoggerFactory.NewLogger("ice")})
		se.SetICEUDPMux(mux)
		se.SetRemoteIPFilter(remote.IP.Equal)
	}
	api := webrtc.NewAPI(webrtc.WithSettingEngine(se))
	pc, err := api.NewPeerConnection(webrtc.Configuration{})
	if err != nil {
		if mux != nil {
			_ = mux.Close()
		}
		return nil, "", unavailable
	}
	ctx, cancel := context.WithCancel(parent)
	p := &Peer{ctx: ctx, cancel: cancel, done: make(chan struct{})}
	pc.OnDataChannel(p.attach)
	pc.OnConnectionStateChange(func(s webrtc.PeerConnectionState) {
		switch s {
		case webrtc.PeerConnectionStateDisconnected, webrtc.PeerConnectionStateFailed, webrtc.PeerConnectionStateClosed:
			cancel()
		}
	})
	context.AfterFunc(ctx, func() {
		if mux != nil {
			_ = mux.Close()
		}
		_ = pc.Close()
		close(p.done)
	})
	answer, err := negotiate(ctx, pc, offer)
	if err != nil || ctx.Err() != nil {
		p.Close()
		return nil, "", unavailable
	}
	timer := time.AfterFunc(6*time.Second, func() {
		if !p.Ready() {
			cancel()
		}
	})
	context.AfterFunc(ctx, func() { timer.Stop() })
	return p, answer, nil
}

func negotiate(ctx context.Context, pc *webrtc.PeerConnection, offer string) (string, error) {
	if pc.SetRemoteDescription(webrtc.SessionDescription{Type: webrtc.SDPTypeOffer, SDP: offer}) != nil {
		return "", unavailable
	}
	answer, err := pc.CreateAnswer(nil)
	if err != nil {
		return "", unavailable
	}
	gathered := webrtc.GatheringCompletePromise(pc)
	if pc.SetLocalDescription(answer) != nil {
		return "", unavailable
	}
	select {
	case <-ctx.Done():
	case <-time.After(1500 * time.Millisecond):
	case <-gathered:
		if d := pc.LocalDescription(); d != nil && len(d.SDP) <= 4096 && strings.Contains(d.SDP, "a=candidate:") {
			return d.SDP, nil
		}
	}
	return "", unavailable
}

func (p *Peer) attach(dc *webrtc.DataChannel) {
	if dc.Label() != label || dc.Protocol() != "" || !dc.Ordered() ||
		dc.MaxRetransmits() != nil || dc.MaxPacketLifeTime() != nil ||
		!p.channel.CompareAndSwap(nil, dc) {
		p.cancel()
		return
	}
	dc.OnMessage(func(webrtc.DataChannelMessage) { p.cancel() })
	dc.OnError(func(error) { p.cancel() })
	dc.OnClose(p.cancel)
}

func (p *Peer) Ready() bool {
	dc := p.channel.Load()
	return p.ctx.Err() == nil && dc != nil && dc.ReadyState() == webrtc.DataChannelStateOpen
}

func (p *Peer) Close() {
	p.cancel()
	<-p.done
}

// Send never drops a fragment from the middle of a packet. A caller seeing an
// error must switch back to the gateway at a fresh keyframe.
func (p *Peer) Send(packet []byte) error {
	p.writer.Lock()
	defer p.writer.Unlock()
	if len(packet) == 0 || len(packet) > maxPacket || !p.Ready() {
		return unavailable
	}
	dc := p.channel.Load()
	if dc.BufferedAmount() > maxPending {
		p.cancel()
		return unavailable
	}
	for len(packet) != 0 {
		n := min(len(packet), payload)
		msg := make([]byte, n+1)
		copy(msg[1:], packet[:n])
		packet = packet[n:]
		if len(packet) == 0 {
			msg[0] = 1
		}
		if p.ctx.Err() != nil || dc.Send(msg) != nil {
			p.cancel()
			return unavailable
		}
	}
	return nil
}
