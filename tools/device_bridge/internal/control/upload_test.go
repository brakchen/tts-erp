package control

import (
	"net"
	"testing"
	"time"
)

func TestUploadKeepsOnlyDecodableTail(t *testing.T) {
	u := &Upload{Session: &Session{done: make(chan struct{})}, ready: make(chan struct{}, 1)}
	defer u.Close()
	a, b := &Meta{DisplayVersion: 1}, &Meta{DisplayVersion: 2}
	offer := func(m *Meta, typ, n byte) {
		t.Helper()
		if !u.offer(m, []byte{typ, n}) {
			t.Fatal("unexpected overflow")
		}
	}
	read := func(m *Meta, typ, n byte) {
		t.Helper()
		got, frame, err := u.Read()
		if err != nil || got != m || len(frame) != 2 || frame[0] != typ || frame[1] != n {
			t.Fatal(got, frame, err)
		}
	}
	offer(a, 1, 1)
	offer(nil, 2, 2)
	offer(nil, 3, 3)
	offer(nil, 2, 4)
	offer(nil, 3, 5)
	read(a, 1, 1)
	read(nil, 2, 4)
	read(nil, 3, 5)
	offer(nil, 3, 6)
	offer(nil, 2, 7)
	offer(b, 1, 8)
	offer(nil, 2, 9)
	read(b, 1, 8)
	read(nil, 2, 9)
	if u.bytes != 0 || u.SkippedPackets() != 4 {
		t.Fatal(u.bytes, u.SkippedPackets())
	}
	for i := 0; i < 128; i++ {
		offer(nil, 3, byte(i))
	}
	if u.offer(nil, []byte{3}) {
		t.Fatal("unbounded queue")
	}
	offer(nil, 2, 1)
	if u.offer(nil, make([]byte, 8<<20)) {
		t.Fatal("unbounded bytes")
	}
}

func TestUploadDuringWriteStallAndIdleClose(t *testing.T) {
	source, peer := net.Pipe()
	defer peer.Close()
	s := &Session{video: source, done: make(chan struct{})}
	u := s.ForUpload()
	defer u.Close()
	peer.SetWriteDeadline(time.Now().Add(3 * time.Second))
	for _, data := range [][]byte{
		packet(configFlag, "000000016764001eacd940a02ff97011000003000100000300320f162d960000000168ebe3cb22c0"),
		packet(keyFlag|25, "000000016588"),
		packet(26, "00000141ab"),
		packet(keyFlag|27, "000000016588"),
		packet(28, "00000141ab"),
	} {
		if _, err := peer.Write(data); err != nil {
			t.Fatal(err)
		}
	}
	// The writer has been paused for two chains. Keep the new static tail.
	for _, typ := range []byte{1, 2, 3} {
		_, f, err := u.Read()
		if err != nil || f[0] != typ {
			t.Fatal(f, err)
		}
	}
	if u.SkippedPackets() != 2 {
		t.Fatal(u.SkippedPackets())
	}
	done := make(chan error, 1)
	go func() { _, _, err := u.Read(); done <- err }()
	u.Close()
	select {
	case err := <-done:
		if err == nil {
			t.Fatal("read after close")
		}
	case <-time.After(time.Second):
		t.Fatal("reader stuck")
	}
}
