package agent

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"github.com/brakchen/tts-erp/tools/device_bridge/internal/adb"
	"github.com/brakchen/tts-erp/tools/device_bridge/internal/enroll"
	"github.com/brakchen/tts-erp/tools/device_bridge/internal/erp"
	"log/slog"
	"maps"
	"runtime"
	"time"
)

type Local struct {
	Version int64
	Aliases map[string]string
	LogDays int
	ADBDir  string
	Managed map[string]bool
	Paused  bool
	Port    int
	WiFi    []string
}

// A saved alias without a Managed entry is a device explicitly removed
// through device.set, including exclusions saved by older clients.
func (cfg Local) access(serial, state string) (remote, managed bool) {
	if allowed, ok := cfg.Managed[serial]; ok {
		return allowed, true
	}
	_, excluded := cfg.Aliases[serial]
	online := !excluded && state == "device" && serialPattern.MatchString(serial)
	return online, online
}

// Reserve slots for explicitly configured phones first. Scanner order is
// stable by hardware serial. Do not mutate persisted remote permissions.
func (cfg Local) reporting(list []adb.Device) (map[string]bool, int) {
	selected := make(map[string]bool)
	for _, d := range list {
		if remote, ok := cfg.Managed[d.Serial]; ok {
			selected[d.Serial] = remote
		}
	}
	skipped := 0
	for _, d := range list {
		if _, ok := selected[d.Serial]; ok {
			continue
		}
		remote, ok := cfg.access(d.Serial, d.State)
		if !ok {
			continue
		}
		if len(selected) >= 200 {
			skipped++
			continue
		}
		selected[d.Serial] = remote
	}
	return selected, skipped
}

// A heartbeat acknowledges a complete snapshot. Only keep route hints for
// that snapshot; these hints never participate in authorization. Published
// maps are immutable because the controller reads them under its own lock.
type scanReport struct {
	lastScan                           time.Time
	scanState, scanReason, reportState string
	reported                           map[string]string
}

func (s *scanReport) pendingReport() {
	s.reported = nil
	if s.reportState != "" {
		s.reportState = "pending"
	}
}

func (r *Reporter) acceptReport(selected map[string]bool) {
	previous := r.reported
	r.reported = nil
	r.reportState = ""
	if r.scanState != "ok" {
		return
	}
	r.reportState = "sent"
	r.reported = make(map[string]string, len(selected))
	active, unconfirmed := 0, 0
	for serial := range selected {
		route := r.routes[serial]
		switch route {
		case "active":
			active++
		case "unconfirmed":
			unconfirmed++
		case "pending", "conflict", "legacy", "disabled", "other_host":
		default:
			route = ""
		}
		r.reported[serial] = route
	}
	if r.event != nil {
		if previous == nil || !maps.Equal(previous, r.reported) {
			if r.routes == nil {
				r.event("report.old", len(selected))
			} else {
				r.event("report.ok", len(selected), active, unconfirmed, len(selected)-active-unconfirmed)
			}
		}
	} else if r.trace != nil {
		msg := fmt.Sprintf("ERP 已确认 %d 台", len(selected))
		if r.routes != nil {
			msg += fmt.Sprintf("，已归属本机 %d 台，未确认绑定或店铺授权 %d 台", active, unconfirmed)
		}
		r.trace("设备上报", msg)
	}
}

type Reporter struct {
	scanReport
	event    func(string, ...int)
	lastGood map[string]string
	routes   map[string]string
	trace    func(string, string)
	failures map[string]string

	Epoch, Seq, Applied    int64
	Interval               time.Duration
	Scan                   func(context.Context) ([]adb.Device, error)
	Send                   func(context.Context, map[string]any) (erp.Result, error)
	Seen                   []adb.Device
	Next, changed, retryAt time.Time
	LastReport             time.Time
	previous               string
	retries                int
	Sync                   bool
	Target                 int64
}

var ErrStale = errors.New("STALE_EPOCH")

func (r *Reporter) Step(ctx context.Context, now time.Time, cfg Local) error {
	list, err := r.Scan(ctx)
	r.Seen = list
	selected, skipped := cfg.reporting(list)
	devices := make([]map[string]any, 0, len(selected))
	for _, d := range list {
		if remote, ok := selected[d.Serial]; ok {
			devices = append(devices, map[string]any{"deviceSerial": d.Serial, "adbState": d.State, "remoteAllowed": remote})
		}
	}
	snapshot := map[string]any{"localRemoteAllowed": !cfg.Paused}
	if err != nil || len(devices) > 200 {
		snapshot["scan"] = "error"
		snapshot["reasonCode"] = "ADB_UNAVAILABLE"
		if len(devices) > 200 {
			snapshot["reasonCode"] = "DEVICE_LIMIT"
		}
	} else {
		snapshot["scan"] = "ok"
		snapshot["devices"] = devices
	}
	r.logScan(list, devices, snapshot, skipped)
	encoded, _ := json.Marshal(snapshot)
	r.lastScan = now
	r.scanState = snapshot["scan"].(string)
	r.scanReason, _ = snapshot["reasonCode"].(string)
	if string(encoded) != r.previous {
		r.previous = string(encoded)
		r.reported = nil
		r.reportState = "pending"
		if r.changed.IsZero() {
			r.changed = now.Add(time.Second)
		}
	}
	if now.Before(r.retryAt) || now.Before(r.Next) && (r.changed.IsZero() || now.Before(r.changed)) {
		return nil
	}
	r.Seq++
	snapshot["requestId"] = enroll.ID()
	snapshot["epoch"] = r.Epoch
	snapshot["seq"] = r.Seq
	snapshot["agentVersion"] = enroll.Version
	snapshot["os"] = runtime.GOOS
	snapshot["appliedVersion"] = r.Applied
	r.routes = nil
	res, err := r.Send(ctx, snapshot)
	if err != nil {
		if r.event != nil && r.reportState != "failed" {
			switch {
			case errors.Is(err, context.DeadlineExceeded):
				r.event("report.timeout")
			case res.Status == 0 || res.Status == 200:
				r.event("report.network")
			default:
				r.event("report.fail", res.Status)
			}
		}
		r.reported = nil
		r.reportState = "failed"
		if res.Code == "STALE_EPOCH" || res.Status == 401 || res.Status == 403 {
			r.result("心跳上报", res, err, time.Time{})
		}
		if res.Code == "STALE_EPOCH" {
			return ErrStale
		}
		if res.Status == 401 || res.Status == 403 {
			return enroll.ErrRepair
		}
		r.retryAt = now.Add(max(backoff(r.retries), res.RetryAfter))
		r.result("心跳上报", res, err, r.retryAt)
		r.retries++
		r.Next = r.retryAt
		slog.Warn("heartbeat deferred", "status", res.Status)
		return nil
	}
	r.acceptReport(selected)
	r.result("心跳上报", res, nil, time.Time{})
	if r.trace != nil {
		r.trace("版本同步", fmt.Sprintf("ERP 目标 v%d，本机已应用 v%d", r.Target, r.Applied))
	}
	r.changed = time.Time{}
	r.retryAt = time.Time{}
	r.retries = 0
	r.LastReport = now
	r.Next = now.Add(r.Interval)
	return nil
}

func newReporter(m *enroll.Manager, s *adb.Scanner) *Reporter {
	r := &Reporter{Epoch: m.Epoch, Interval: 30 * time.Second, Scan: s.Scan}
	r.Send = func(ctx context.Context, body map[string]any) (erp.Result, error) {
		var reply struct {
			DeviceRoutes       map[string]string
			Epoch, AcceptedSeq int64
			TargetVersion      *int64
			SyncRequired       *bool
			ServerTime         time.Time
		}
		result, err := m.Do(ctx, "/me/heartbeat", "", body, &reply)
		if err != nil {
			return result, err
		}
		if result.Status != 200 || reply.Epoch != r.Epoch || reply.AcceptedSeq != r.Seq || reply.TargetVersion == nil || *reply.TargetVersion < 0 || reply.SyncRequired == nil || reply.ServerTime.IsZero() {
			return result, errors.New("INVALID_HEARTBEAT")
		}
		r.routes = reply.DeviceRoutes
		r.Target = *reply.TargetVersion
		r.Sync = *reply.SyncRequired
		return result, nil
	}
	return r
}
