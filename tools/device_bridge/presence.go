package main

import (
	"bytes"
	"context"
	"encoding/json"
	"github.com/brakchen/tts-erp/tools/device_bridge/internal/adb"
	"io"
	"log"
	"net/http"
	"time"
)

const (
	adbDevicesQuery     = adb.Query
	presenceHTTPTimeout = 5 * time.Second
	presenceStartDelay  = 2 * time.Second
)

type adbDevice = adb.Device

func parseADBDeviceList(payload string) []adbDevice { return adb.Parse(payload) }
func queryADBDevices(host string, port int) ([]adbDevice, error) {
	return adb.List(context.Background(), host, port)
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
