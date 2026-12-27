package direct

import (
	"bytes"
	"context"
	"net"
	"strconv"
	"strings"
	"testing"
	"time"

	"github.com/pion/ice/v4"
	"github.com/pion/webrtc/v4"
)

func testLAN(t *testing.T) net.IP {
	t.Helper()
	addrs, err := net.InterfaceAddrs()
	if err != nil {
		t.Fatal(err)
	}
	for _, addr := range addrs {
		if n, ok := addr.(*net.IPNet); ok && private4(n.IP) {
			return n.IP.To4()
		}
	}
	t.Skip("no private IPv4 interface")
	return nil
}

func testBrowser(t *testing.T, ip net.IP, name string, opts *webrtc.DataChannelInit) (*webrtc.PeerConnection, *webrtc.DataChannel, string) {
	t.Helper()
	var se webrtc.SettingEngine
	se.SetNetworkTypes([]webrtc.NetworkType{webrtc.NetworkTypeUDP4})
	se.SetIPFilter(ip.Equal)
	se.SetICEMulticastDNSMode(ice.MulticastDNSModeDisabled)
	api := webrtc.NewAPI(webrtc.WithSettingEngine(se))
	pc, err := api.NewPeerConnection(webrtc.Configuration{})
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = pc.Close() })
	dc, err := pc.CreateDataChannel(name, opts)
	if err != nil {
		t.Fatal(err)
	}
	offer, err := pc.CreateOffer(nil)
	if err != nil {
		t.Fatal(err)
	}
	return pc, dc, offer.SDP
}

func TestOfferRestrictions(t *testing.T) {
	ip := net.IPv4(192, 168, 1, 2)
	_, _, offer := testBrowser(t, ip, label, nil)
	if _, ok := parseOffer(ip.To4(), offer); !ok {
		t.Fatal("expected a data-only offer")
	}
	for _, bad := range []string{
		"",
		offer + strings.Repeat("x", 4100),
		offer + "a=candidate:1 1 udp 1 192.168.1.1 5000 typ host\r\n",
		offer + "a=remote-candidates:1 192.168.1.1 5000\r\n",
		strings.Replace(offer, "m=application", "a=ice-lite\r\nm=application", 1),
		offer + "m=video 9 UDP/TLS/RTP/SAVPF 96\r\n",
		strings.Replace(offer, "m=application", "m=audio", 1),
		strings.Replace(offer, "UDP/DTLS/SCTP", "TCP/DTLS/SCTP", 1),
	} {
		if _, ok := parseOffer(ip.To4(), bad); ok {
			t.Fatal("accepted an invalid offer")
		}
	}
	for _, addr := range []string{"", "127.0.0.1", "169.254.1.1", "198.51.100.10", "::1", "fc00::1"} {
		if p, answer, err := Accept(t.Context(), net.ParseIP(addr), offer); err == nil || p != nil || answer != "" {
			t.Fatal("invalid LAN address")
		}
	}
}

func TestCanceledPeer(t *testing.T) {
	ip := testLAN(t)
	_, _, offer := testBrowser(t, ip, label, nil)
	ctx, cancel := context.WithCancel(t.Context())
	defer cancel()
	p, _, err := Accept(ctx, ip, offer)
	if err != nil {
		t.Fatal(err)
	}
	cancel()
	select {
	case <-p.done:
	case <-time.After(2 * time.Second):
		t.Fatal("pending handshake not canceled")
	}
	p.Close()
	if p.Ready() || p.Send([]byte{1}) == nil {
		t.Fatal("canceled peer accepted data")
	}
	if _, _, err := Accept(ctx, ip, offer); err == nil {
		t.Fatal("accepted canceled session")
	}
}

func TestActiveCandidateRestrictions(t *testing.T) {
	local := net.IPv4(192, 168, 2, 90)
	_, _, offer := testBrowser(t, local, label, nil)
	const line = "a=candidate:1 1 UDP 2130706431 192.168.10.31 32768 typ host\r\n"
	for _, port := range []string{"32768", "65535"} {
		remote, ok := parseOffer(local, offer+strings.Replace(line, "32768", port, 1))
		if !ok || remote == nil || remote.IP.String() != "192.168.10.31" || strconv.Itoa(remote.Port) != port {
			t.Fatal("expected canonical LAN host candidate")
		}
	}
	for _, change := range [][2]string{
		{"32768", "32767"}, {"32768", "65536"}, {"32768", "032768"}, {"32768", "+32768"},
		{"UDP", "udp"}, {"UDP", "TCP"}, {"2130706431", "1"}, {"typ host", "typ srflx"},
		{"1 1 UDP", "1 2 UDP"}, {"typ host", "typ host generation 0"}, {"UDP ", "UDP  "},
		{"typ host", "typ host "}, {"candidate:", "candidate: "},
		{"192.168.10.31", "192.168.10.0"}, {"192.168.10.31", "192.168.10.255"},
		{"192.168.10.31", "192.168.2.90"}, {"192.168.10.31", "10.1.2.3"}, {"192.168.10.31", "127.0.0.1"},
		{"192.168.10.31", "::ffff:192.168.10.31"}, {"192.168.10.31", "example.invalid"},
	} {
		if _, ok := parseOffer(local, offer+strings.Replace(line, change[0], change[1], 1)); ok {
			t.Fatalf("allowed invalid candidate edit %v", change)
		}
	}
	for _, bad := range []string{offer + line + line, strings.Replace(offer, "m=application", line+"m=application", 1)} {
		if _, ok := parseOffer(local, bad); ok {
			t.Fatal("allowed duplicate or session-level candidate")
		}
	}
}

func hostEndpoint(t *testing.T, answer string, ip net.IP) *net.UDPAddr {
	t.Helper()
	var result *net.UDPAddr
	for _, line := range strings.Split(answer, "\r\n") {
		if !strings.HasPrefix(line, "a=candidate:") {
			continue
		}
		fields := strings.Fields(line)
		if len(fields) < 8 || fields[2] != "udp" || fields[4] != ip.String() || fields[6] != "typ" || fields[7] != "host" {
			t.Fatal("unexpected ICE candidate")
		}
		port, err := strconv.Atoi(fields[5])
		if err != nil || port <= 0 || (result != nil && result.Port != port) {
			t.Fatal("expected a single allocated port")
		}
		result = &net.UDPAddr{IP: ip, Port: port}
	}
	if result == nil {
		t.Fatal("missing host candidate")
	}
	return result
}

func TestActivePeerReleasesPort(t *testing.T) {
	ip := testLAN(t)
	pc, _, offer := testBrowser(t, ip, label, nil)
	gathered := webrtc.GatheringCompletePromise(pc)
	if pc.SetLocalDescription(webrtc.SessionDescription{Type: webrtc.SDPTypeOffer, SDP: offer}) != nil {
		t.Fatal("set offer")
	}
	select {
	case <-gathered:
	case <-time.After(2 * time.Second):
		t.Fatal("gather timeout")
	}
	// Only the socket layer is exercised with a self-hosted client. Accept
	// rejects local destinations before starting ICE.
	remote := hostEndpoint(t, pc.LocalDescription().SDP, ip)
	offer += "a=candidate:1 1 UDP 2130706431 " + ip.String() + " " + strconv.Itoa(remote.Port) + " typ host\r\n"
	ctx, cancel := context.WithCancel(t.Context())
	defer cancel()
	p, answer, err := startPeer(ctx, ip, remote, offer)
	if err != nil {
		t.Fatal(err)
	}
	defer p.Close()
	endpoint := hostEndpoint(t, answer, ip)
	if strings.Contains(answer, "a=ice-lite") || pc.SetRemoteDescription(webrtc.SessionDescription{Type: webrtc.SDPTypeAnswer, SDP: answer}) != nil {
		t.Fatal("active answer")
	}
	until := time.After(5 * time.Second)
	for !p.Ready() {
		select {
		case <-until:
			t.Fatal("active ICE timeout")
		case <-p.done:
			t.Fatal("active channel closed")
		case <-time.After(10 * time.Millisecond):
		}
	}
	cancel()
	select {
	case <-p.done:
	case <-time.After(2 * time.Second):
		t.Fatal("active ICE cleanup timeout")
	}
	reused, err := net.ListenUDP("udp4", endpoint)
	if err != nil {
		t.Fatal("port still held after peer cancellation")
	}
	reused.Close()
}

func TestRejectUnexpectedChannel(t *testing.T) {
	ordered, retries := false, uint16(0)
	for _, tc := range []struct {
		name string
		opts *webrtc.DataChannelInit
	}{
		{"other", nil},
		{label, &webrtc.DataChannelInit{Ordered: &ordered}},
		{label, &webrtc.DataChannelInit{MaxRetransmits: &retries}},
		{label, nil},
	} {
		_, dc, _ := testBrowser(t, net.IPv4(10, 0, 0, 1), tc.name, tc.opts)
		ctx, cancel := context.WithCancel(t.Context())
		p := &Peer{ctx: ctx, cancel: cancel}
		p.attach(dc)
		if tc.name == label && tc.opts == nil {
			if ctx.Err() != nil {
				t.Fatal("rejected first channel")
			}
			p.attach(dc)
		}
		rejected := ctx.Err() != nil
		cancel()
		if !rejected {
			t.Fatal("accepted unexpected channel")
		}
	}
}

func TestPassiveVideo(t *testing.T) {
	ip := testLAN(t)
	pc, dc, offer := testBrowser(t, ip, label, nil)
	received := make(chan webrtc.DataChannelMessage, 4)
	dc.OnMessage(func(m webrtc.DataChannelMessage) { received <- m })
	if pc.SetLocalDescription(webrtc.SessionDescription{Type: webrtc.SDPTypeOffer, SDP: offer}) != nil {
		t.Fatal("set offer")
	}
	p, answer, err := Accept(t.Context(), ip, offer)
	if err != nil {
		t.Fatal(err)
	}
	defer p.Close()
	hostEndpoint(t, answer, ip)
	if !strings.Contains(answer, "a=ice-lite") {
		t.Fatal("missing passive candidate")
	}
	if pc.SetRemoteDescription(webrtc.SessionDescription{Type: webrtc.SDPTypeAnswer, SDP: answer}) != nil {
		t.Fatal("set answer")
	}
	ctx, cancel := context.WithTimeout(t.Context(), 5*time.Second)
	defer cancel()
	for !p.Ready() {
		select {
		case <-ctx.Done():
			t.Fatal("timeout")
		case <-p.done:
			t.Fatal("closed during handshake")
		case <-time.After(10 * time.Millisecond):
		}
	}
	video := bytes.Repeat([]byte{0, 1, 254, 255}, 10000)
	if p.Send(nil) == nil || p.Send(make([]byte, maxPacket+1)) == nil || p.Send(video) != nil {
		t.Fatal("video packet bounds")
	}
	var got []byte
	for range 3 {
		select {
		case msg := <-received:
			if msg.IsString || len(msg.Data) < 2 || len(msg.Data) > 16384 {
				t.Fatal("bad fragment")
			}
			got = append(got, msg.Data[1:]...)
			if msg.Data[0] > 1 || (msg.Data[0] == 1) != (len(got) == len(video)) {
				t.Fatal("bad final flag")
			}
		case <-ctx.Done():
			t.Fatal("missing video")
		}
	}
	if !bytes.Equal(got, video) {
		t.Fatal("message differs")
	}
	if dc.Send([]byte{1}) != nil {
		t.Fatal("unexpected premature close")
	}
	select {
	case <-p.done:
	case <-ctx.Done():
		t.Fatal("accepted inbound data")
	}
	if p.Ready() || p.Send(video) == nil {
		t.Fatal("still writable")
	}
}
