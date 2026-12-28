package control

import (
	"bytes"
	"encoding/binary"
	"fmt"
	"io"
	"testing"
	"time"
)

type tapSink struct {
	sink
	calls     int
	failAfter int
}

func (c *tapSink) Write(b []byte) (int, error) {
	c.calls++
	if c.failAfter > 0 && len(b) == 64 {
		n, _ := c.sink.Write(b[:c.failAfter])
		return n, io.ErrShortWrite
	}
	return c.sink.Write(b)
}

func setupTap(t *testing.T) (*Session, Identity, *tapSink) {
	t.Helper()
	c := &tapSink{}
	s := &Session{inputState: inputState{serial: "TEST01"}, input: c, done: make(chan struct{})}
	t.Cleanup(s.Close)
	id := Identity{"sid", "stream", "TEST01"}
	if s.Bind(id, time.Now().Add(time.Minute)) != nil || s.changeDisplay(Meta{Width: 640, Height: 360, DisplayVersion: 1}) != nil {
		t.Fatal("bind")
	}
	c.buf.Reset()
	c.calls = 0
	return s, id, c
}

func touchCommand(phase string, seq, version int, x float64) []byte {
	return fmt.Appendf(nil, `{"type":"touch","phase":"%s","seq":%d,"displayVersion":%d,"x":%g,"y":1}`, phase, seq, version, x)
}

func TestAtomicTap(t *testing.T) {
	s, id, c := setupTap(t)
	cmd := touchCommand("tap", 1, 1, .5)
	if s.Input(id, cmd) == nil || c.calls != 0 {
		t.Fatal("accepted without negotiation")
	}
	cmd = touchCommand("tap", 2, 1, .5)
	if s.InputWithTap(id, cmd) != nil || c.calls != 1 || c.buf.Len() != 64 || s.down {
		t.Fatal("tap not written atomically")
	}
	b := c.buf.Bytes()
	be := binary.BigEndian
	if b[0] != 2 || b[1] != 0 || b[32] != 2 || b[33] != 1 || !bytes.Equal(b[2:22], b[34:54]) ||
		be.Uint32(b[10:]) != 320 || be.Uint32(b[14:]) != 359 || be.Uint16(b[18:]) != 640 || be.Uint16(b[20:]) != 360 ||
		be.Uint16(b[22:]) != 65535 || be.Uint16(b[54:]) != 0 {
		t.Fatal("incorrect DOWN/UP")
	}
	if s.InputWithTap(id, cmd) == nil || s.InputWithTap(id, touchCommand("up", 3, 1, .5)) == nil || c.calls != 1 {
		t.Fatal("replay or trailing UP")
	}
	if s.InputWithTap(id, touchCommand("down", 4, 1, 0)) != nil || s.InputWithTap(id, touchCommand("tap", 5, 1, 1)) == nil || !s.down || s.x != 0 || c.calls != 2 {
		t.Fatal("tap interrupted active pointer")
	}
	if s.InputWithTap(id, touchCommand("up", 6, 1, 0)) != nil || c.calls != 3 || s.down {
		t.Fatal("original UP")
	}
	if s.changeDisplay(Meta{Width: 360, Height: 640, DisplayVersion: 2}) != nil {
		t.Fatal("rotate")
	}
	for _, raw := range [][]byte{
		touchCommand("tap", 7, 1, 1), touchCommand("tap", 8, 2, -.1), touchCommand("tap", 9, 2, 1.1),
		[]byte(`{"type":"touch","phase":"tap","seq":10,"displayVersion":2,"x":0}`),
	} {
		if s.InputWithTap(id, raw) == nil || c.calls != 3 {
			t.Fatal("invalid touch accepted")
		}
	}
	if s.InputWithTap(id, touchCommand("tap", 11, 2, 1)) != nil || c.calls != 4 {
		t.Fatal("new display")
	}
	s.expiry = time.Now().Add(-time.Second)
	if s.InputWithTap(id, touchCommand("tap", 12, 2, 1)) == nil || c.calls != 4 {
		t.Fatal("expired lease")
	}
	s.Close()
	if c.calls != 4 {
		t.Fatal("stray CANCEL on close")
	}
}

func TestAtomicTapShortWriteCloses(t *testing.T) {
	for _, n := range []int{1, 32, 45, 63} {
		s, id, c := setupTap(t)
		c.failAfter = n
		if s.InputWithTap(id, touchCommand("tap", 1, 1, .5)) != errTarget || !s.closed.Load() || s.down {
			t.Fatal("partial tap didn't stop session")
		}
		if n == 32 {
			if c.calls != 2 || c.buf.Len() != 64 || c.buf.Bytes()[33] != 3 {
				t.Fatal("unreleased DOWN")
			}
		} else if c.calls != 1 || c.buf.Len() != n {
			t.Fatal("appended to partial packet")
		}
		if s.InputWithTap(id, touchCommand("tap", 2, 1, .5)) == nil {
			t.Fatal("retry after close")
		}
	}
}
