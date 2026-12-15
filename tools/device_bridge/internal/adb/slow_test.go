package adb

import (
	"fmt"
	"io"
	"net"
	"sync/atomic"
	"testing"
	"time"
)

func TestReviewScan(t *testing.T) {
	l, e := net.Listen("tcp", "127.0.0.1:0")
	if e != nil {
		t.Fatal(e)
	}
	defer l.Close()
	var slow atomic.Bool
	var hits atomic.Int32
	go func() {
		for {
			conn, e := l.Accept()
			if e != nil {
				return
			}
			go func(c net.Conn) {
				defer c.Close()
				read := func() string { n, _ := readADBLength(c); b := make([]byte, n); io.ReadFull(c, b); return string(b) }
				cmd := read()
				if cmd == "host:devices" {
					s := "TESTUSB01\tdevice\n"
					for i := 1; i <= 5; i++ {
						s += fmt.Sprintf("192.0.2.%d:5555\tdevice\n", i)
					}
					fmt.Fprintf(c, "OKAY%04x%s", len(s), s)
					return
				}
				id := cmd[len(cmd)-6]
				if id == '5' {
					hits.Add(1)
				} else if slow.Load() {
					io.Copy(io.Discard, c)
					return
				}
				fmt.Fprint(c, "OKAY")
				read()
				fmt.Fprintf(c, "OKAYTESTWIFI0%c\n", id)
			}(conn)
		}
	}()
	s := Scanner{Port: l.Addr().(*net.TCPAddr).Port}
	for i := 0; i < 2; i++ {
		slow.Store(i > 0)
		hits.Store(0)
		start := time.Now()
		dev, err := s.Scan(t.Context())
		if hits.Load() != 1 || s.Targets["TESTWIFI05"] == "" || (i > 0 && err == nil) {
			t.Fatal(dev, err)
		}
		t.Log("slow", slow.Load(), "took", time.Since(start), "count", len(dev), "05 probes", hits.Load(), "05 target", s.Targets["TESTWIFI05"], "err", err)
	}
}
