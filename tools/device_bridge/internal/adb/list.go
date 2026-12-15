package adb

import (
	"context"
	"fmt"
	"io"
	"net"
	"strconv"
	"strings"
	"time"
)

const Query = "000chost:devices"

type Device struct {
	Serial string `json:"deviceSerial"`
	State  string `json:"adbState"`
}

// mapADBState keeps the ERP contract small: anything that is not one of these
// three states is reported as unknown instead of leaking adb transport states.
func mapADBState(state string) string {
	switch state {
	case "device", "offline", "unauthorized":
		return state
	default:
		return "unknown"
	}
}

func Parse(payload string) []Device {
	devices := make([]Device, 0, 4)
	for _, line := range strings.Split(payload, "\n") {
		line = strings.TrimRight(line, "\r")
		if line == "" {
			continue
		}
		fields := strings.Split(line, "\t")
		if len(fields) < 2 {
			continue
		}
		serial := strings.TrimSpace(fields[0])
		if serial == "" {
			continue
		}
		devices = append(devices, Device{Serial: serial, State: mapADBState(strings.TrimSpace(fields[1]))})
	}
	return devices
}

// queryADBDevices speaks the ADB smart-socket protocol directly so presence
// does not depend on the adb CLI being on PATH.
func List(ctx context.Context, host string, port int) ([]Device, error) {
	return query(ctx, host, port, false)
}
func query(ctx context.Context, host string, port int, validate bool) ([]Device, error) {
	address := net.JoinHostPort(host, strconv.Itoa(port))
	conn, err := (&net.Dialer{Timeout: 2 * time.Second}).DialContext(ctx, "tcp", address)
	if err != nil {
		return nil, err
	}
	defer conn.Close()
	stop := context.AfterFunc(ctx, func() { conn.Close() })
	defer stop()
	if err := conn.SetDeadline(time.Now().Add(3 * time.Second)); err != nil {
		return nil, err
	}
	if _, err := conn.Write([]byte(Query)); err != nil {
		return nil, err
	}

	status := make([]byte, 4)
	if _, err := io.ReadFull(conn, status); err != nil {
		return nil, err
	}
	length, err := readADBLength(conn)
	if err != nil {
		return nil, err
	}
	payload := make([]byte, length)
	if _, err := io.ReadFull(conn, payload); err != nil {
		return nil, err
	}
	if string(status) != "OKAY" {
		return nil, fmt.Errorf("adb devices failed: %s", strings.TrimSpace(string(payload)))
	}
	if validate {
		return strict(string(payload))
	}
	return Parse(string(payload)), nil
}

func readADBLength(reader io.Reader) (int, error) {
	raw := make([]byte, 4)
	if _, err := io.ReadFull(reader, raw); err != nil {
		return 0, err
	}
	value, err := strconv.ParseInt(string(raw), 16, 32)
	if err != nil || value < 0 || value > 1<<20 {
		return 0, fmt.Errorf("invalid adb payload length %q", raw)
	}
	return int(value), nil
}
