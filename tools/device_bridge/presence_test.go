package main

import (
	"encoding/json"
	"fmt"
	"io"
	"log"
	"net"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
)

func TestParseADBDeviceList(t *testing.T) {
	payload := "TESTPHONE\tdevice\r\nTESTOFFLINE\toffline\nTESTAUTH\tunauthorized\nTESTODD\trecovery\nmalformed\n"
	devices := parseADBDeviceList(payload)
	want := []adbDevice{
		{Serial: "TESTPHONE", State: "device"},
		{Serial: "TESTOFFLINE", State: "offline"},
		{Serial: "TESTAUTH", State: "unauthorized"},
		{Serial: "TESTODD", State: "unknown"},
	}
	if len(devices) != len(want) {
		t.Fatalf("devices = %+v", devices)
	}
	for index, device := range devices {
		if device != want[index] {
			t.Fatalf("device[%d] = %+v, want %+v", index, device, want[index])
		}
	}
}

func startFakeADBDevices(t *testing.T, status, payload string) (string, int) {
	t.Helper()
	listener, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatalf("listen: %v", err)
	}
	t.Cleanup(func() { _ = listener.Close() })
	go func() {
		conn, err := listener.Accept()
		if err != nil {
			return
		}
		defer conn.Close()
		request := make([]byte, len(adbDevicesQuery))
		_, _ = io.ReadFull(conn, request)
		_, _ = fmt.Fprintf(conn, "%s%04x%s", status, len(payload), payload)
	}()
	addr := listener.Addr().(*net.TCPAddr)
	return addr.IP.String(), addr.Port
}

func TestQueryADBDevices(t *testing.T) {
	host, port := startFakeADBDevices(t, "OKAY", "TESTPHONE\tdevice\n")
	devices, err := queryADBDevices(host, port)
	if err != nil {
		t.Fatalf("query: %v", err)
	}
	if len(devices) != 1 || devices[0].Serial != "TESTPHONE" || devices[0].State != "device" {
		t.Fatalf("devices = %+v", devices)
	}
}

func TestQueryADBDevicesFailure(t *testing.T) {
	host, port := startFakeADBDevices(t, "FAIL", "device not found")
	_, err := queryADBDevices(host, port)
	if err == nil || !strings.Contains(err.Error(), "device not found") {
		t.Fatalf("err = %v", err)
	}
}

func TestPresenceReporterPostsDevices(t *testing.T) {
	adbHost, adbPort := startFakeADBDevices(t, "OKAY", "TESTPHONE\tdevice\n")

	var gotPath, gotAuth string
	var payload map[string]any
	erp := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		gotPath = r.URL.Path
		gotAuth = r.Header.Get("Authorization")
		body, _ := io.ReadAll(r.Body)
		_ = json.Unmarshal(body, &payload)
		w.WriteHeader(http.StatusOK)
	}))
	defer erp.Close()

	reporter := &presenceReporter{
		cfg: config{
			ErpURL:    erp.URL,
			ErpAPIKey: "TEST_key",
			ADBHost:   adbHost,
			ADBPort:   adbPort,
		},
		logger: log.New(io.Discard, "", 0),
		client: erp.Client(),
	}
	reporter.report()

	if gotPath != "/v2/daily-video/device-presence" {
		t.Fatalf("path = %q", gotPath)
	}
	if gotAuth != "Bearer TEST_key" {
		t.Fatalf("authorization = %q", gotAuth)
	}
	devices, ok := payload["devices"].([]any)
	if !ok || len(devices) != 1 {
		t.Fatalf("payload = %+v", payload)
	}
	device, _ := devices[0].(map[string]any)
	if device["deviceSerial"] != "TESTPHONE" || device["adbState"] != "device" {
		t.Fatalf("device = %+v", device)
	}
}
