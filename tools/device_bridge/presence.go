package main

import (
	"bytes"
	"encoding/json"
	"fmt"
	"io"
	"log"
	"net"
	"net/http"
	"strconv"
	"strings"
	"time"
)

const (
	adbDevicesQuery     = "000chost:devices"
	presenceDialTimeout = 2 * time.Second
	presenceIOTimeout   = 3 * time.Second
	presenceHTTPTimeout = 5 * time.Second
	presenceStartDelay  = 2 * time.Second
	adbMaxPayload       = 1 << 20
)

type adbDevice struct {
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

func parseADBDeviceList(payload string) []adbDevice {
	devices := make([]adbDevice, 0, 4)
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
		devices = append(devices, adbDevice{Serial: serial, State: mapADBState(strings.TrimSpace(fields[1]))})
	}
	return devices
}

// queryADBDevices speaks the ADB smart-socket protocol directly so presence
// does not depend on the adb CLI being on PATH.
func queryADBDevices(host string, port int) ([]adbDevice, error) {
	address := net.JoinHostPort(host, strconv.Itoa(port))
	conn, err := net.DialTimeout("tcp", address, presenceDialTimeout)
	if err != nil {
		return nil, err
	}
	defer conn.Close()
	if err := conn.SetDeadline(time.Now().Add(presenceIOTimeout)); err != nil {
		return nil, err
	}
	if _, err := conn.Write([]byte(adbDevicesQuery)); err != nil {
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
	return parseADBDeviceList(string(payload)), nil
}

func readADBLength(reader io.Reader) (int, error) {
	raw := make([]byte, 4)
	if _, err := io.ReadFull(reader, raw); err != nil {
		return 0, err
	}
	value, err := strconv.ParseInt(string(raw), 16, 32)
	if err != nil || value < 0 || value > adbMaxPayload {
		return 0, fmt.Errorf("invalid adb payload length %q", raw)
	}
	return int(value), nil
}

type presenceReporter struct {
	cfg      config
	logger   *log.Logger
	client   *http.Client
	reported bool
}

func startPresenceReporter(cfg config, logger *log.Logger) {
	if cfg.ErpURL == "" || cfg.ErpAPIKey == "" {
		logger.Printf("device presence disabled: set TTS_ERP_API_URL and TTS_ERP_API_KEY to enable it")
		return
	}
	reporter := &presenceReporter{
		cfg:    cfg,
		logger: logger,
		client: &http.Client{Timeout: presenceHTTPTimeout},
	}
	go func() {
		time.Sleep(presenceStartDelay)
		reporter.report()
		ticker := time.NewTicker(cfg.PresencePeriod)
		defer ticker.Stop()
		for range ticker.C {
			reporter.report()
		}
	}()
}

func (r *presenceReporter) report() {
	devices, err := queryADBDevices(r.cfg.ADBHost, r.cfg.ADBPort)
	if err != nil && ensureADBServer(r.cfg, r.logger) {
		devices, err = queryADBDevices(r.cfg.ADBHost, r.cfg.ADBPort)
	}
	if err != nil {
		r.logger.Printf("presence: adb query failed: %v", err)
		return
	}
	if len(devices) == 0 {
		r.logger.Printf("presence: adb reports no devices; keeping the last known state")
		return
	}

	body, err := json.Marshal(map[string]any{"devices": devices})
	if err != nil {
		r.logger.Printf("presence: encode failed: %v", err)
		return
	}
	endpoint := r.cfg.ErpURL + "/v2/daily-video/device-presence"
	request, err := http.NewRequest(http.MethodPost, endpoint, bytes.NewReader(body))
	if err != nil {
		r.logger.Printf("presence: request failed: %v", err)
		return
	}
	request.Header.Set("Authorization", "Bearer "+r.cfg.ErpAPIKey)
	request.Header.Set("Content-Type", "application/json")

	response, err := r.client.Do(request)
	if err != nil {
		r.logger.Printf("presence: report failed: %v", err)
		return
	}
	defer response.Body.Close()
	_, _ = io.Copy(io.Discard, response.Body)
	if response.StatusCode >= 300 {
		r.logger.Printf("presence: erp returned %s", response.Status)
		return
	}
	if !r.reported {
		r.reported = true
		r.logger.Printf("presence: reported %d devices to %s", len(devices), endpoint)
	}
}
