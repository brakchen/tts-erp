package agent

import (
	"context"
	"errors"
	"github.com/brakchen/tts-erp/tools/device_bridge/internal/adb"
	"github.com/brakchen/tts-erp/tools/device_bridge/internal/agentconfig"
	"github.com/brakchen/tts-erp/tools/device_bridge/internal/credential"
	"github.com/brakchen/tts-erp/tools/device_bridge/internal/enroll"
	"log/slog"
	"math/rand/v2"
	"os"
	"time"
)

// Serve serializes identity changes. One boot request ID survives transient retries.
func Serve(ctx context.Context, dir string) error {
	m := enroll.New(dir, HTTPClient())
	var retry int
	var seq int64
	for ctx.Err() == nil {
		err := m.Resume(ctx)
		if err == nil && m.Due() {
			err = m.Rotate(ctx)
		}
		if err == nil && m.Epoch == 0 {
			err = m.Boot(ctx)
		}
		if err == nil {
			err = connected(ctx, dir, m, &seq)
		}
		if errors.Is(err, ErrStale) {
			slog.Warn("stale instance stopped")
			return Wait(ctx)
		}
		delay := time.Hour
		if err != nil {
			if errors.Is(err, enroll.ErrUnpaired) || errors.Is(err, enroll.ErrRepair) || errors.Is(err, credential.ErrDecode) || errors.Is(err, credential.ErrAccess) {
				slog.Warn("agent requires local attention", "code", err.Error())
				return Wait(ctx)
			}
			slog.Warn("identity sync failed", "code", err.Error())
			delay = max(backoff(retry), m.RetryAfter)
			retry++
		} else {
			retry = 0
		}
		select {
		case <-ctx.Done():
			return ctx.Err()
		case <-time.After(delay):
		}
	}
	return ctx.Err()
}

func backoff(attempt int) time.Duration {
	schedule := [...]int{1, 2, 4, 8, 15, 30, 60}
	base := time.Duration(schedule[min(attempt, len(schedule)-1)]) * time.Second
	return base + rand.N(base/5)
}

func connected(ctx context.Context, dir string, m *enroll.Manager, seq *int64) error {
	var cfg Local
	if err := credential.Load(dir, "local.dat", &cfg); err != nil && !errors.Is(err, os.ErrNotExist) {
		return err
	}
	scanner := &adb.Scanner{Port: cfg.Port, WiFi: cfg.WiFi}
	reporter := newReporter(m, scanner)
	reporter.Seq = *seq
	worker := agentconfig.NewWorker(m.Do)
	worker.Trigger()
	defer func() { *seq = reporter.Seq }()
	tick := time.NewTicker(time.Second)
	defer tick.Stop()
	for {
		if m.Due() {
			if err := m.Rotate(ctx); err != nil {
				return err
			}
		}
		now := time.Now()
		if worker.Due(now) {
			res, err := worker.Step(ctx, now, func(r agentconfig.Revision, tag string) error {
				reporter.Interval = time.Duration(r.Payload.PresenceSeconds) * time.Second
				reporter.Next = now.Add(reporter.Interval)
				if reporter.LastReport.IsZero() {
					reporter.Next = time.Time{}
				}
				return nil
			}, backoff)
			if res.Status == 401 || res.Status == 403 {
				return m.Disable()
			}
			if err != nil {
				slog.Warn("configuration unavailable", "status", res.Status)
			}
		}
		if err := reporter.Step(ctx, time.Now(), cfg); err != nil {
			if errors.Is(err, enroll.ErrRepair) {
				return m.Disable()
			}
			return err
		}
		if reporter.Sync {
			worker.Trigger()
			reporter.Sync = false
		}
		select {
		case <-ctx.Done():
			return ctx.Err()
		case <-tick.C:
		}
	}
}
