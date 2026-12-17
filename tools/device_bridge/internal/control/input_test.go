package control

import (
	"bytes"
	"encoding/binary"
	"net"
	"strings"
	"testing"
	"time"
)

type sink struct {
	net.Conn
	buf bytes.Buffer
}

func (c *sink) Write(b []byte) (int, error)      { return c.buf.Write(b) }
func (c *sink) SetWriteDeadline(time.Time) error { return nil }
func (c *sink) Close() error                     { return nil }
func TestWhitelist(t *testing.T) {
	c := &sink{}
	s := Session{inputState: inputState{serial: "TEST01"}, input: c, done: make(chan struct{})}
	defer s.Close()
	id := Identity{"sid", "stream", "TEST01"}
	other := Identity{"sid", "stream", "TEST02"}
	if s.Bind(other, time.Now().Add(time.Minute)) == nil || s.Bind(id, time.Now().Add(-time.Second)) == nil || s.Bind(id, time.Now().Add(time.Minute)) != nil {
		t.Fatal("identity")
	}
	c.buf.Reset()
	s.changeDisplay(Meta{Width: 640, Height: 360, DisplayVersion: 1})
	down := []byte(`{"type":"touch","phase":"down","x":0.5,"y":1,"displayVersion":1,"seq":1}`)
	if s.Input(other, down) == nil || c.buf.Len() != 0 || s.Input(id, down) != nil || s.Input(id, down) == nil {
		t.Fatal("target or sequence")
	}
	b := c.buf.Bytes()
	if len(b) != 32 || binary.BigEndian.Uint32(b[10:]) != 320 || binary.BigEndian.Uint32(b[14:]) != 359 {
		t.Fatal("coordinates")
	}
	s.changeDisplay(Meta{Width: 360, Height: 640, DisplayVersion: 2})
	if c.buf.Len() != 64 || c.buf.Bytes()[33] != 3 {
		t.Fatal("pointer not released")
	}
	for _, raw := range []string{
		`{"type":"touch","phase":"down","x":0,"y":1,"displayVersion":1,"seq":2}`,
		`{"type":"touch","phase":"down","x":-1,"y":1,"displayVersion":2,"seq":3}`,
		`{"type":"key","key":"home","seq":4,"serial":"TEST02"}`,
		`{"type":"key","key":"power","seq":5}`,
		`{"type":"shell","seq":6}`, string(make([]byte, 8193)),
	} {
		if s.Input(id, []byte(raw)) == nil || c.buf.Len() != 64 {
			t.Fatal("invalid input")
		}
	}
	key := []byte(`{"type":"key","key":"back","seq":7}`)
	if s.Input(id, key) != nil || c.buf.Len() != 92 || c.buf.Bytes()[69] != 4 || c.buf.Bytes()[79] != 1 {
		t.Fatal("key pair")
	}
	if s.Input(id, []byte(`{"type":"touch","phase":"down","x":0,"y":1,"displayVersion":2,"seq":8}`)) != nil {
		t.Fatal("second touch")
	}
	s.Close()
	if s.Input(id, []byte(`{"type":"key","key":"home","seq":9}`)) == nil || c.buf.Len() != 156 || c.buf.Bytes()[125] != 3 {
		t.Fatal("queued input")
	}
}

func TestBindWakesDisplay(t *testing.T) {
	c := &sink{}
	s := Session{inputState: inputState{serial: "TEST01"}, input: c, done: make(chan struct{})}
	defer s.Close()
	id := Identity{"sid", "stream", "TEST01"}
	if err := s.Bind(id, time.Now().Add(time.Minute)); err != nil {
		t.Fatal(err)
	}
	if !bytes.Equal(c.buf.Bytes(), []byte{10, 1}) {
		t.Fatalf("display power message = %v", c.buf.Bytes())
	}
}

func TestKeyboardAndTextInput(t *testing.T) {
	c := &sink{}
	s := Session{inputState: inputState{serial: "TEST01"}, input: c, done: make(chan struct{})}
	defer s.Close()
	id := Identity{"sid", "stream", "TEST01"}
	if err := s.Bind(id, time.Now().Add(time.Minute)); err != nil {
		t.Fatal(err)
	}
	c.buf.Reset()
	if err := s.changeDisplay(Meta{Width: 640, Height: 360, DisplayVersion: 1}); err != nil {
		t.Fatal(err)
	}
	if err := s.Input(id, []byte(`{"type":"key","key":"enter","seq":1}`)); err != nil {
		t.Fatal(err)
	}
	if got := c.buf.Bytes(); len(got) != 28 || binary.BigEndian.Uint32(got[2:]) != 66 || binary.BigEndian.Uint32(got[16:]) != 66 || got[15] != 1 {
		t.Fatal("enter key pair")
	}
	text := "TTS123"
	if err := s.Input(id, []byte(`{"type":"text","text":"`+text+`","seq":2}`)); err != nil {
		t.Fatal(err)
	}
	got := c.buf.Bytes()[28:]
	if len(got) != 5+len(text) || got[0] != 1 || binary.BigEndian.Uint32(got[1:]) != uint32(len(text)) || string(got[5:]) != text {
		t.Fatal("text message")
	}
	for _, raw := range []string{
		`{"type":"key","key":"power","seq":3}`,
		`{"type":"text","text":"","seq":4}`,
		`{"type":"text","text":"` + strings.Repeat("A", 301) + `","seq":5}`,
		`{"type":"text","text":"TEST\u0000","seq":6}`,
		`{"type":"key","key":"back","text":"TEST","seq":7}`,
		`{"type":"key","key":"back","text":"","seq":8}`,
		`{"type":"text","text":"TEST","key":"back","seq":9}`,
		`{"type":"key","key":"back","text":null,"seq":10}`,
		`{"type":"text","text":null,"seq":11}`,
	} {
		before := c.buf.Len()
		if s.Input(id, []byte(raw)) == nil || c.buf.Len() != before {
			t.Fatal("invalid keyboard input", raw)
		}
	}
	longText := strings.Repeat("A", 300)
	before := c.buf.Len()
	if err := s.Input(id, []byte(`{"type":"text","text":"`+longText+`","seq":12}`)); err != nil {
		t.Fatal("max text", err)
	}
	got = c.buf.Bytes()[before:]
	if len(got) != 5+len(longText) || got[0] != 1 || binary.BigEndian.Uint32(got[1:]) != uint32(len(longText)) || string(got[5:]) != longText {
		t.Fatal("max text message")
	}
}

func TestKeyWhitelist(t *testing.T) {
	keys := map[string]uint32{
		"back": 4, "home": 3, "recent": 187, "enter": 66, "backspace": 67,
		"delete": 112, "tab": 61, "escape": 111, "up": 19, "down": 20,
		"left": 21, "right": 22, "cursorHome": 122, "cursorEnd": 123,
		"pageUp": 92, "pageDown": 93, "insert": 124,
	}
	for key, code := range keys {
		c := &sink{}
		s := Session{inputState: inputState{serial: "TEST01"}, input: c, done: make(chan struct{})}
		id := Identity{"sid", "stream", "TEST01"}
		if s.Bind(id, time.Now().Add(time.Minute)) != nil || s.changeDisplay(Meta{Width: 640, Height: 360, DisplayVersion: 1}) != nil {
			t.Fatal("setup")
		}
		c.buf.Reset()
		if err := s.Input(id, []byte(`{"type":"key","key":"`+key+`","seq":1}`)); err != nil {
			t.Fatalf("%s: %v", key, err)
		}
		got := c.buf.Bytes()
		if len(got) != 28 || got[15] != 1 || binary.BigEndian.Uint32(got[2:]) != code || binary.BigEndian.Uint32(got[16:]) != code {
			t.Fatalf("%s: %x", key, got)
		}
		s.Close()
	}
}

func TestHardExpiry(t *testing.T) {
	s := Session{inputState: inputState{serial: "TEST01"}, input: &sink{}, done: make(chan struct{})}
	id := Identity{"sid", "stream", "TEST01"}
	if s.Bind(id, time.Now().Add(50*time.Millisecond)) != nil {
		t.Fatal("bind")
	}
	select {
	case <-s.Done():
	case <-time.After(time.Second):
		t.Fatal("timer")
	}
	if s.Renew(id, time.Now().Add(time.Minute)) == nil {
		t.Fatal("revived")
	}
}
