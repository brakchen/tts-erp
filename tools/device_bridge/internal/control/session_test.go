package control

import (
	"fmt"
	"io"
	"net"
	"strconv"
	"testing"
	"time"
)

func command(c net.Conn) string {
	var raw [4]byte
	if _, e := io.ReadFull(c, raw[:]); e != nil {
		return ""
	}
	n, _ := strconv.ParseUint(string(raw[:]), 16, 16)
	buf := make([]byte, n)
	io.ReadFull(c, buf)
	return string(buf)
}
func TestPin(t *testing.T) {
	for _, tc := range []struct {
		addr, actual string
		ok           bool
	}{
		{"TEST0001", "TEST0001", true},
		{"192.168.1.5:5555", "TEST0001", true},
		{"192.168.1.5:5555", "TEST0002", false},
	} {
		listener, e := net.Listen("tcp", "127.0.0.1:0")
		if e != nil {
			t.Fatal(e)
		}
		defer listener.Close()
		done := make(chan bool, 1)
		go func() {
			accept := func(expected string) net.Conn {
				c, e := listener.Accept()
				if e != nil {
					return nil
				}
				c.SetDeadline(time.Now().Add(time.Second))
				if command(c) != expected {
					c.Close()
					return nil
				}
				return c
			}
			first := accept("host:devices-l")
			if first == nil {
				done <- false
				return
			}
			list := tc.addr + " device transport_id:9\nTEST0002 device transport_id:10\n"
			fmt.Fprintf(first, "OKAY%04x%s", len(list), list)
			first.Close()
			c := accept("host:transport-id:9")
			if c == nil {
				done <- false
				return
			}
			io.WriteString(c, "OKAY")
			if command(c) != "shell:getprop ro.serialno" {
				c.Close()
				done <- false
				return
			}
			io.WriteString(c, "OKAY"+tc.actual+"\n")
			c.Close()
			if tc.ok {
				gone := accept("host:transport-id:9")
				if gone == nil {
					done <- false
					return
				}
				io.WriteString(gone, "FAIL")
				gone.Close()
			}
			done <- true
		}()
		target, e := pin(t.Context(), listener.Addr().(*net.TCPAddr).Port, "TEST0001", tc.addr)
		if (e == nil) != tc.ok {
			t.Fatal(tc, e)
		}
		if tc.ok {
			if _, e = target.open(t.Context(), "sync:"); e == nil {
				t.Fatal("disconnected target accepted")
			}
		}
		select {
		case ok := <-done:
			if !ok {
				t.Fatal("wrong transport")
			}
		case <-time.After(3 * time.Second):
			t.Fatal("timeout")
		}
	}
}
func TestTruncatedDisconnect(t *testing.T) {
	video, peer := net.Pipe()
	input, other := net.Pipe()
	defer other.Close()
	s := Session{video: video, input: input, done: make(chan struct{})}
	peer.Close()
	if _, _, e := s.Read(); e == nil {
		t.Fatal("truncated")
	}
	s.Close()
	other.SetReadDeadline(time.Now().Add(time.Second))
	if _, e := other.Read(make([]byte, 1)); e != io.EOF {
		t.Fatal(e)
	}
}
