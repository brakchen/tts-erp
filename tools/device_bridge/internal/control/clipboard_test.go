package control

import (
	"bufio"
	"bytes"
	"encoding/binary"
	"encoding/json"
	"fmt"
	"io"
	"net"
	"sync"
	"testing"
	"time"
)

type peerFrame struct {
	typ     byte
	raw     []byte
	action  byte
	key     uint32
	copyKey byte
	seq     uint64
	paste   bool
	text    string
}

type peerConfig struct {
	initial    string
	respondGet func(index int) bool
	dropAck    bool
	ignoreSet  bool
	ackGate    <-chan struct{}
	onPaste    func(*fakePeer)
	onAnyFrame func(*fakePeer, peerFrame)
}

type fakePeer struct {
	t         *testing.T
	conn      net.Conn
	cfg       peerConfig
	mu        sync.Mutex
	clipboard string
	frames    []peerFrame
	getCount  int
	done      chan struct{}
}

func newFakePeer(t *testing.T, conn net.Conn, cfg peerConfig) *fakePeer {
	p := &fakePeer{t: t, conn: conn, cfg: cfg, clipboard: cfg.initial, done: make(chan struct{})}
	go p.loop()
	return p
}

func (p *fakePeer) loop() {
	defer close(p.done)
	r := bufio.NewReader(p.conn)
	for {
		f, err := readPeerFrame(r)
		if err != nil {
			return
		}
		p.mu.Lock()
		p.frames = append(p.frames, f)
		reply := p.handleLocked(f)
		onPaste := p.cfg.onPaste
		onAny := p.cfg.onAnyFrame
		p.mu.Unlock()
		if len(reply) > 0 {
			if f.typ == 9 && f.seq != 0 && p.cfg.ackGate != nil {
				<-p.cfg.ackGate
			}
			if _, err := p.conn.Write(reply); err != nil {
				return
			}
		}
		if onAny != nil {
			onAny(p, f)
		}
		if f.typ == 0 && f.action == 1 && f.key == 279 && onPaste != nil {
			onPaste(p)
		}
	}
}

func (p *fakePeer) handleLocked(f peerFrame) []byte {
	switch f.typ {
	case 8:
		p.getCount++
		respond := true
		if p.cfg.respondGet != nil {
			respond = p.cfg.respondGet(p.getCount)
		}
		if respond {
			return encodeDeviceClipboard(p.clipboard)
		}
	case 9:
		if !p.cfg.ignoreSet {
			p.clipboard = f.text
		}
		if f.seq != 0 && !p.cfg.dropAck {
			return encodeDeviceAck(f.seq)
		}
	}
	return nil
}

func (p *fakePeer) setClipboard(s string) {
	p.mu.Lock()
	p.clipboard = s
	p.mu.Unlock()
}

func (p *fakePeer) clipboardNow() string {
	p.mu.Lock()
	defer p.mu.Unlock()
	return p.clipboard
}

func (p *fakePeer) snapshot() []peerFrame {
	p.mu.Lock()
	defer p.mu.Unlock()
	out := make([]peerFrame, len(p.frames))
	copy(out, p.frames)
	return out
}

func (p *fakePeer) reset() {
	p.mu.Lock()
	p.frames = nil
	p.mu.Unlock()
}

func (p *fakePeer) waitFrames(t *testing.T, n int, timeout time.Duration) []peerFrame {
	t.Helper()
	deadline := time.Now().Add(timeout)
	for {
		frames := p.snapshot()
		if len(frames) >= n {
			return frames
		}
		if time.Now().After(deadline) {
			t.Fatalf("timed out waiting for %d frames, got %d: %+v", n, len(frames), frames)
		}
		time.Sleep(5 * time.Millisecond)
	}
}

func encodeDeviceClipboard(text string) []byte {
	b := make([]byte, 5+len(text))
	b[0] = 0
	binary.BigEndian.PutUint32(b[1:], uint32(len(text)))
	copy(b[5:], text)
	return b
}

func encodeDeviceAck(seq uint64) []byte {
	var b [9]byte
	b[0] = 1
	binary.BigEndian.PutUint64(b[1:], seq)
	return b[:]
}

func readPeerFrame(r *bufio.Reader) (peerFrame, error) {
	typ, err := r.ReadByte()
	if err != nil {
		return peerFrame{}, err
	}
	f := peerFrame{typ: typ, raw: []byte{typ}}
	readN := func(n int) ([]byte, error) {
		b := make([]byte, n)
		if _, err := io.ReadFull(r, b); err != nil {
			return nil, err
		}
		f.raw = append(f.raw, b...)
		return b, nil
	}
	switch typ {
	case 0:
		b, err := readN(13)
		if err != nil {
			return f, err
		}
		f.action = b[0]
		f.key = binary.BigEndian.Uint32(b[1:5])
	case 1:
		b, err := readN(4)
		if err != nil {
			return f, err
		}
		n := binary.BigEndian.Uint32(b)
		text, err := readN(int(n))
		if err != nil {
			return f, err
		}
		f.text = string(text)
	case 2:
		if _, err := readN(31); err != nil {
			return f, err
		}
	case 8:
		b, err := readN(1)
		if err != nil {
			return f, err
		}
		f.copyKey = b[0]
	case 9:
		h, err := readN(13)
		if err != nil {
			return f, err
		}
		f.seq = binary.BigEndian.Uint64(h[0:8])
		f.paste = h[8] != 0
		n := binary.BigEndian.Uint32(h[9:13])
		text, err := readN(int(n))
		if err != nil {
			return f, err
		}
		f.text = string(text)
	case 10:
		if _, err := readN(1); err != nil {
			return f, err
		}
	default:
		return f, fmt.Errorf("unexpected control frame type %d", typ)
	}
	return f, nil
}

func newClipboardSession(t *testing.T, cfg peerConfig) (*Session, Identity, *fakePeer) {
	t.Helper()
	client, server := net.Pipe()
	peer := newFakePeer(t, server, cfg)
	s := &Session{inputState: inputState{serial: "TEST01"}, input: client, done: make(chan struct{})}
	id := Identity{"sid", "stream", "TEST01"}
	if err := s.Bind(id, time.Now().Add(time.Minute)); err != nil {
		t.Fatal(err)
	}
	if err := s.changeDisplay(Meta{Width: 640, Height: 360, DisplayVersion: 1}); err != nil {
		t.Fatal(err)
	}
	peer.waitFrames(t, 1, time.Second)
	peer.reset()
	t.Cleanup(func() {
		s.Close()
		server.Close()
		select {
		case <-peer.done:
		case <-time.After(2 * time.Second):
			t.Error("peer loop did not exit")
		}
	})
	return s, id, peer
}

func encodeTextInput(t *testing.T, text string, seq uint64) []byte {
	t.Helper()
	payload, err := json.Marshal(map[string]any{"type": "text", "text": text, "seq": seq})
	if err != nil {
		t.Fatal(err)
	}
	return payload
}

func sendText(t *testing.T, s *Session, id Identity, seq uint64, text string) error {
	t.Helper()
	return s.Input(id, encodeTextInput(t, text, seq))
}

func encodeSetFrame(seq uint64, paste bool, text string) []byte {
	b := make([]byte, 14+len(text))
	b[0] = 9
	binary.BigEndian.PutUint64(b[1:], seq)
	if paste {
		b[9] = 1
	}
	binary.BigEndian.PutUint32(b[10:], uint32(len(text)))
	copy(b[14:], text)
	return b
}

func encodeKeyFrame(action byte, key uint32) []byte {
	b := make([]byte, 14)
	b[0] = 0
	b[1] = action
	binary.BigEndian.PutUint32(b[2:], key)
	return b
}

func TestKeystrokesAndNumbersRemainInjectText(t *testing.T) {
	s, id, peer := newClipboardSession(t, peerConfig{initial: "OLD", respondGet: func(int) bool { return true }})
	for i, text := range []string{"123456", "!", "A", "z", string(bytes.Repeat([]byte("7"), 300))} {
		if err := sendText(t, s, id, uint64(i+1), text); err != nil {
			t.Fatalf("%q: %v", text, err)
		}
		frames := peer.waitFrames(t, i+1, time.Second)
		f := frames[i]
		want := make([]byte, 5+len(text))
		want[0] = 1
		binary.BigEndian.PutUint32(want[1:], uint32(len(text)))
		copy(want[5:], text)
		if !bytes.Equal(f.raw, want) {
			t.Fatalf("%q: frame = %x, want %x", text, f.raw, want)
		}
	}
}

func TestClipboardSetReadbackPasteRestoreProtocol(t *testing.T) {
	for _, text := range []string{"中文", "🙂", "中文ABC🙂123", "demo27", "hello world !?", "TTS123", "Aa", string(bytes.Repeat([]byte("Z"), 300))} {
		t.Run(text, func(t *testing.T) {
			s, id, peer := newClipboardSession(t, peerConfig{initial: "OLD", respondGet: func(int) bool { return true }})
			if err := sendText(t, s, id, 1, text); err != nil {
				t.Fatal(err)
			}
			frames := peer.waitFrames(t, 7, 2*time.Second)
			if len(frames) != 7 {
				t.Fatalf("frames = %d: %+v", len(frames), frames)
			}
			if !bytes.Equal(frames[0].raw, []byte{8, 0}) || frames[0].typ != 8 || frames[0].copyKey != 0 {
				t.Fatalf("save get = %x", frames[0].raw)
			}
			if want := encodeSetFrame(1, false, text); !bytes.Equal(frames[1].raw, want) {
				t.Fatalf("set = %x, want %x", frames[1].raw, want)
			}
			if !bytes.Equal(frames[2].raw, []byte{8, 0}) {
				t.Fatalf("readback get = %x", frames[2].raw)
			}
			if want := encodeKeyFrame(0, 279); !bytes.Equal(frames[3].raw, want) {
				t.Fatalf("paste down = %x, want %x", frames[3].raw, want)
			}
			if want := encodeKeyFrame(1, 279); !bytes.Equal(frames[4].raw, want) {
				t.Fatalf("paste up = %x, want %x", frames[4].raw, want)
			}
			if !bytes.Equal(frames[5].raw, []byte{8, 0}) {
				t.Fatalf("restore get = %x", frames[5].raw)
			}
			if want := encodeSetFrame(0, false, "OLD"); !bytes.Equal(frames[6].raw, want) {
				t.Fatalf("restore set = %x, want %x", frames[6].raw, want)
			}
			if got := peer.clipboardNow(); got != "OLD" {
				t.Fatalf("clipboard = %q, want OLD", got)
			}
		})
	}
}

func TestClipboardReadbackMismatchNoPaste(t *testing.T) {
	s, id, peer := newClipboardSession(t, peerConfig{
		initial:    "OLD",
		respondGet: func(int) bool { return true },
		ignoreSet:  true,
	})
	start := time.Now()
	if err := sendText(t, s, id, 1, "中文"); err == nil {
		t.Fatal("expected readback mismatch error")
	}
	if elapsed := time.Since(start); elapsed > 2*time.Second {
		t.Fatalf("mismatch took %s", elapsed)
	}
	frames := peer.waitFrames(t, 3, time.Second)
	time.Sleep(100 * time.Millisecond)
	frames = peer.snapshot()
	for _, f := range frames[2:] {
		if (f.typ == 0 && f.key == 279) || (f.typ == 9 && f.seq == 0) {
			t.Fatalf("unexpected paste or restore after mismatch: %+v", frames)
		}
	}
	if len(frames) != 3 {
		t.Fatalf("frames = %d: %+v", len(frames), frames)
	}
	if got := peer.clipboardNow(); got != "OLD" {
		t.Fatalf("clipboard overwritten: %q", got)
	}
	// Single keys remain usable after the failed clipboard transaction.
	if err := sendText(t, s, id, 2, "K"); err != nil {
		t.Fatalf("ascii after mismatch: %v", err)
	}
	peer.waitFrames(t, 4, time.Second)
}

func TestClipboardReadbackTimeoutNoPaste(t *testing.T) {
	s, id, peer := newClipboardSession(t, peerConfig{
		initial:    "OLD",
		respondGet: func(index int) bool { return index == 1 },
	})
	start := time.Now()
	if err := sendText(t, s, id, 1, "你好"); err == nil {
		t.Fatal("expected readback timeout error")
	}
	if elapsed := time.Since(start); elapsed > 2*time.Second {
		t.Fatalf("readback timeout took %s", elapsed)
	}
	peer.waitFrames(t, 3, time.Second)
	time.Sleep(100 * time.Millisecond)
	frames := peer.snapshot()
	if len(frames) != 3 {
		t.Fatalf("frames = %d: %+v", len(frames), frames)
	}
	for _, f := range frames {
		if f.typ == 0 && f.key == 279 {
			t.Fatalf("unexpected paste after timeout: %+v", frames)
		}
		if f.typ == 9 && f.seq == 0 {
			t.Fatalf("unexpected restore after timeout: %+v", frames)
		}
	}
	if err := sendText(t, s, id, 2, "K"); err != nil {
		t.Fatalf("ascii after timeout: %v", err)
	}
	peer.waitFrames(t, 4, time.Second)
}

func TestClipboardUserChangeNotOverwritten(t *testing.T) {
	s, id, peer := newClipboardSession(t, peerConfig{
		initial:    "OLD",
		respondGet: func(int) bool { return true },
		onPaste: func(p *fakePeer) {
			p.setClipboard("USER_NEW")
		},
	})
	if err := sendText(t, s, id, 1, "你好"); err != nil {
		t.Fatal(err)
	}
	peer.waitFrames(t, 6, 2*time.Second)
	time.Sleep(150 * time.Millisecond)
	frames := peer.snapshot()
	if len(frames) != 6 {
		t.Fatalf("frames = %d: %+v", len(frames), frames)
	}
	last := frames[len(frames)-1]
	if last.typ != 8 {
		t.Fatalf("expected final restore check GET, got %+v", last)
	}
	for _, f := range frames {
		if f.typ == 9 && f.seq == 0 {
			t.Fatalf("restore overwrote user clipboard: %+v", frames)
		}
	}
	if got := peer.clipboardNow(); got != "USER_NEW" {
		t.Fatalf("clipboard = %q, want USER_NEW", got)
	}
}

func TestClipboardOldUnknownStillPastes(t *testing.T) {
	s, id, peer := newClipboardSession(t, peerConfig{
		initial:    "OLD",
		respondGet: func(index int) bool { return index > 1 },
	})
	start := time.Now()
	if err := sendText(t, s, id, 1, "中文"); err != nil {
		t.Fatal(err)
	}
	if elapsed := time.Since(start); elapsed < 100*time.Millisecond {
		t.Fatalf("expected save timeout before paste, took %s", elapsed)
	}
	frames := peer.waitFrames(t, 5, 2*time.Second)
	time.Sleep(100 * time.Millisecond)
	frames = peer.snapshot()
	if len(frames) != 5 {
		t.Fatalf("frames = %d: %+v", len(frames), frames)
	}
	if !bytes.Equal(frames[0].raw, []byte{8, 0}) {
		t.Fatalf("save get = %x", frames[0].raw)
	}
	if want := encodeSetFrame(1, false, "中文"); !bytes.Equal(frames[1].raw, want) {
		t.Fatalf("set = %x, want %x", frames[1].raw, want)
	}
	if !bytes.Equal(frames[2].raw, []byte{8, 0}) || !bytes.Equal(frames[3].raw, encodeKeyFrame(0, 279)) || !bytes.Equal(frames[4].raw, encodeKeyFrame(1, 279)) {
		t.Fatalf("frames after set: %+v", frames)
	}
	for _, f := range frames {
		if f.typ == 9 && f.seq == 0 {
			t.Fatalf("restore attempted with unknown old clipboard: %+v", frames)
		}
	}
	if got := peer.clipboardNow(); got != "中文" {
		t.Fatalf("clipboard = %q, want new text", got)
	}
}

func TestClipboardCloseInterruptsWait(t *testing.T) {
	t.Run("set_ack_wait", func(t *testing.T) {
		s, id, peer := newClipboardSession(t, peerConfig{
			initial:    "OLD",
			respondGet: func(int) bool { return true },
			dropAck:    true,
		})
		done := make(chan error, 1)
		go func() { done <- sendText(t, s, id, 1, "中文") }()
		peer.waitFrames(t, 2, time.Second)
		closed := time.Now()
		s.Close()
		select {
		case err := <-done:
			if err == nil {
				t.Fatal("expected error after close")
			}
			if elapsed := time.Since(closed); elapsed > 500*time.Millisecond {
				t.Fatalf("close waited %s", elapsed)
			}
		case <-time.After(500 * time.Millisecond):
			t.Fatal("Input blocked after Close")
		}
		time.Sleep(100 * time.Millisecond)
		for _, f := range peer.snapshot() {
			if f.typ == 0 && f.key == 279 {
				t.Fatalf("paste sent after close: %+v", peer.snapshot())
			}
		}
	})

	t.Run("save_get_wait", func(t *testing.T) {
		s, id, peer := newClipboardSession(t, peerConfig{
			initial:    "OLD",
			respondGet: func(int) bool { return false },
		})
		done := make(chan error, 1)
		go func() { done <- sendText(t, s, id, 1, "中文") }()
		peer.waitFrames(t, 1, time.Second)
		closed := time.Now()
		s.Close()
		select {
		case err := <-done:
			if err == nil {
				t.Fatal("expected error after close")
			}
			if elapsed := time.Since(closed); elapsed > 500*time.Millisecond {
				t.Fatalf("close waited %s", elapsed)
			}
		case <-time.After(500 * time.Millisecond):
			t.Fatal("Input blocked after Close")
		}
		time.Sleep(100 * time.Millisecond)
		for _, f := range peer.snapshot() {
			if f.typ == 9 || (f.typ == 0 && f.key == 279) {
				t.Fatalf("set or paste sent after close: %+v", peer.snapshot())
			}
		}
	})
}

func TestClipboardTransactionsSerialized(t *testing.T) {
	gate := make(chan struct{})
	s, id, peer := newClipboardSession(t, peerConfig{
		initial:    "OLD",
		respondGet: func(int) bool { return true },
		ackGate:    gate,
	})
	first := make(chan error, 1)
	go func() { first <- sendText(t, s, id, 1, "第一") }()
	peer.waitFrames(t, 2, time.Second)
	second := make(chan error, 1)
	go func() { second <- sendText(t, s, id, 2, "第二") }()
	time.Sleep(150 * time.Millisecond)
	if got := len(peer.snapshot()); got != 2 {
		t.Fatalf("second transaction interleaved while first waits: %d frames", got)
	}
	close(gate)
	for i, ch := range []chan error{first, second} {
		select {
		case err := <-ch:
			if err != nil {
				t.Fatalf("input %d: %v", i+1, err)
			}
		case <-time.After(2 * time.Second):
			t.Fatalf("input %d did not finish", i+1)
		}
	}
	frames := peer.waitFrames(t, 14, 2*time.Second)
	for txn, offset := range []int{0, 7} {
		text := []string{"第一", "第二"}[txn]
		seq := uint64(txn + 1)
		base := frames[offset : offset+7]
		if base[0].typ != 8 || base[0].copyKey != 0 {
			t.Fatalf("txn %d: save get %+v", txn, base[0])
		}
		if want := encodeSetFrame(seq, false, text); !bytes.Equal(base[1].raw, want) {
			t.Fatalf("txn %d: set %x want %x", txn, base[1].raw, want)
		}
		if base[2].typ != 8 {
			t.Fatalf("txn %d: readback get %+v", txn, base[2])
		}
		if !bytes.Equal(base[3].raw, encodeKeyFrame(0, 279)) || !bytes.Equal(base[4].raw, encodeKeyFrame(1, 279)) {
			t.Fatalf("txn %d: paste %+v %+v", txn, base[3], base[4])
		}
		if base[5].typ != 8 {
			t.Fatalf("txn %d: restore get %+v", txn, base[5])
		}
		if want := encodeSetFrame(0, false, "OLD"); !bytes.Equal(base[6].raw, want) {
			t.Fatalf("txn %d: restore %x want %x", txn, base[6].raw, want)
		}
	}
	if got := peer.clipboardNow(); got != "OLD" {
		t.Fatalf("clipboard = %q, want OLD", got)
	}
}

func TestClipboardAckTimeoutNoPaste(t *testing.T) {
	s, id, peer := newClipboardSession(t, peerConfig{
		initial:    "OLD",
		respondGet: func(int) bool { return true },
		dropAck:    true,
	})
	start := time.Now()
	if err := sendText(t, s, id, 1, "中文"); err == nil {
		t.Fatal("expected ack timeout error")
	}
	if elapsed := time.Since(start); elapsed > 2*time.Second {
		t.Fatalf("ack timeout took %s", elapsed)
	}
	peer.waitFrames(t, 2, time.Second)
	time.Sleep(100 * time.Millisecond)
	for _, f := range peer.snapshot() {
		if (f.typ == 0 && f.key == 279) || (f.typ == 9 && f.seq == 0) {
			t.Fatalf("unexpected paste or restore after ack timeout: %+v", peer.snapshot())
		}
	}
}
