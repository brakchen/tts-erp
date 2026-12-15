package agent

import (
	"context"
	"errors"
	"github.com/brakchen/tts-erp/tools/device_bridge/internal/credential"
	"github.com/brakchen/tts-erp/tools/device_bridge/internal/enroll"
	"log/slog"
	"math/rand/v2"
	"time"
)

// Serve serializes identity changes. One boot request ID survives transient retries.
func Serve(ctx context.Context, dir string) error {
	m := enroll.New(dir, HTTPClient())
	var retry int
	for ctx.Err() == nil {
		err := m.Resume(ctx)
		if err == nil && m.Due() {
			err = m.Rotate(ctx)
		}
		if err == nil && m.Epoch == 0 {
			err = m.Boot(ctx)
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
