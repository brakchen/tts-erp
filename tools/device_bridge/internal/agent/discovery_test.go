package agent

import (
	"context"
	"fmt"
	"github.com/brakchen/tts-erp/tools/device_bridge/internal/adb"
	"io"
	"net"
	"testing"
	"time"
)

func TestReviewMixed(t *testing.T) {
	l, e := net.Listen("tcp", "127.0.0.1:0")
	if e != nil {
		t.Fatal(e)
	}
	defer l.Close()
	go func() {
		for {
			c, e := l.Accept()
			if e != nil {
				return
			}
			var n int
			fmt.Fscanf(c, "%04x", &n)
			buf := make([]byte, n)
			io.ReadFull(c, buf)
			if string(buf) == "host:devices" {
				s := "TESTUSB01\tdevice\n"
				fmt.Fprintf(c, "OKAY%04x%s", len(s), s)
			} else {
				fmt.Fprint(c, "FAIL0004test")
			}
			c.Close()
		}
	}()
	scanner := adb.Scanner{Port: l.Addr().(*net.TCPAddr).Port}
	dev, err := scanner.Scan(t.Context())
	if err != nil || len(dev) != 1 {
		t.Fatal(err)
	}
	stopped := false
	c := Controller{State: "connected", Local: Local{Managed: map[string]bool{"TESTUSB01": true}}, Serial: "TESTUSB01", Policy: true, Seen: dev, targets: scanner.Targets, Stop: func(string) { stopped = true }}
	scanner.WiFi = []string{"192.168.1.90"}
	c.Seen, err = scanner.Scan(t.Context())
	c.updateTargets(scanner.Targets)
	if err != nil || stopped || len(c.Seen) != 1 {
		t.Fatal("wifi failure disrupted USB", err)
	}
	c.State = "attention"
	c.Local.Port = scanner.Port
	c.Seen = nil
	c.scanWaiting(t.Context(), &scanner)
	if len(c.Seen) != 1 || c.allowed("TESTUSB01") {
		t.Fatal("unpaired discovery or gate")
	}
}
func TestRecoveryThrottle(t *testing.T) {
	s := &adb.Scanner{Port: 5037}
	attempts := 0
	recover := func(context.Context, int) { attempts++ }
	now := time.Now()
	var next time.Time
	for _, sec := range []int{0, 1, 30} {
		recoverADB(t.Context(), s, &next, now.Add(time.Duration(sec)*time.Second), recover)
	}
	s.Port = 5038
	recoverADB(t.Context(), s, &next, now.Add(time.Hour), recover)
	if attempts != 2 {
		t.Fatal(attempts)
	}
}
