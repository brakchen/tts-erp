package adb

import (
	"context"
	"fmt"
	"io"
	"net"
	"strconv"
	"testing"
)

func TestMixed(t *testing.T) {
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
			go func() {
				defer c.Close()
				for {
					n, e := readADBLength(c)
					if e != nil {
						return
					}
					b := make([]byte, n)
					io.ReadFull(c, b)
					switch string(b) {
					case "host:devices":
						s := "192.0.2.1:5555\tdevice\nTESTPHONE01\tdevice\n192.0.2.2:5555\tdevice\n"
						fmt.Fprintf(c, "OKAY%04x%s", len(s), s)
						return
					case "host:transport:192.0.2.1:5555", "host:transport:192.0.2.2:5555":
						fmt.Fprint(c, "OKAY")
						id := b[len(b)-6]
						n, _ := readADBLength(c)
						body := make([]byte, n)
						io.ReadFull(c, body)
						if string(body) != "shell:getprop ro.serialno" {
							t.Error("unexpected query")
						}
						fmt.Fprintf(c, "OKAYTESTPHONE0%c\n", id)
						return
					default:
						t.Error("unexpected command")
						return
					}
				}
			}()
		}
	}()
	_, p, _ := net.SplitHostPort(l.Addr().String())
	port, _ := strconv.Atoi(p)
	s := Scanner{Port: port}
	got, err := s.Scan(context.Background())
	if err != nil || len(got) != 2 || got[1].Serial != "TESTPHONE02" || s.Targets["TESTPHONE01"] != "TESTPHONE01" {
		t.Fatal(got, err)
	}
	if _, err := strict("broken"); err == nil {
		t.Fatal("malformed scan cleared devices")
	}
}

func TestWiFiScope(t *testing.T) {
	for _, value := range []string{"192.168.1.3", "192.168.1.3:5555"} {
		if ep, e := Endpoint(value); e != nil || ep != "192.168.1.3:5555" {
			t.Fatal(ep, e)
		}
	}
	for _, value := range []string{"127.0.0.1", "192.168.1.3:5037", "example.com", "192.168.1.0/24"} {
		if _, e := Endpoint(value); e == nil {
			t.Fatal(value)
		}
	}
}
