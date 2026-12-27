package agent

import (
	"context"
	"errors"
	"github.com/brakchen/tts-erp/tools/device_bridge/internal/adb"
	"github.com/brakchen/tts-erp/tools/device_bridge/internal/channel"
	"github.com/brakchen/tts-erp/tools/device_bridge/internal/control"
	"github.com/brakchen/tts-erp/tools/device_bridge/internal/localapi"

	"github.com/brakchen/tts-erp/tools/device_bridge/internal/credential"
	"github.com/brakchen/tts-erp/tools/device_bridge/internal/enroll"
	"log/slog"
	"math/rand/v2"
	"os"
	"time"
)

// Serve serializes identity changes. One boot request ID survives transient retries.
func Serve(ctx context.Context, dir string) error {
	c := &Controller{Dir: dir, State: "starting", Wake: make(chan struct{}, 1), Presence: 30, Poll: 60}
	if err := credential.Load(dir, "local.dat", &c.Local); err != nil && !errors.Is(err, os.ErrNotExist) {
		return err
	}
	if c.Local.LogDays == 0 {
		c.Local.LogDays = 7
	}
	l, err := localapi.Listen()
	if err != nil {
		return err
	}
	startPackagedADB(ctx, c.Local.Port)
	c.record("start")
	defer func() { c.mu.Lock(); defer c.mu.Unlock(); c.record("stop") }()
	ctx, cancel := context.WithCancel(ctx)
	defer cancel()
	go func() {
		if localapi.Serve(ctx, l, c.handle) != nil && ctx.Err() == nil {
			cancel()
		}
	}()
	m := enroll.New(dir, HTTPClient())
	waiting := &adb.Scanner{}
	var retry int
	var seq int64
	for ctx.Err() == nil {
		c.mu.Lock()
		c.Register = false
		c.mu.Unlock()
		stage := "身份同步"
		err := m.Resume(ctx)
		// A network outage during boot must not invalidate the local installation.
		if id := m.AgentID(); err == nil && len(id) >= 6 {
			c.mu.Lock()
			c.MaskedID = "..." + id[len(id)-6:]
			c.mu.Unlock()
		}
		if err == nil && m.Due() {
			stage = "凭证轮换"
			err = m.Rotate(ctx)
		}
		if err == nil && m.Epoch == 0 {
			stage = "启动握手"
			err = m.Boot(ctx)
		}
		if err == nil {
			c.trace("服务连接", "握手完成")
			stage = "运行连接"
			err = runConnected(ctx, dir, m, &seq, c)
		}
		if errors.Is(err, ErrStale) {
			slog.Warn("stale instance stopped")
			c.mu.Lock()
			c.State = "attention"
			c.LastError = "STALE_EPOCH"
			c.Seen = nil
			c.Verified = false
			c.Policy = false
			c.mu.Unlock()
			return Wait(ctx)
		}
		delay := time.Hour
		if err != nil {
			if errors.Is(err, enroll.ErrUnpaired) || errors.Is(err, enroll.ErrRepair) || errors.Is(err, credential.ErrDecode) || errors.Is(err, credential.ErrAccess) {
				slog.Warn("agent requires local attention", "code", err.Error())
				c.mu.Lock()
				c.LastError = err.Error()
				c.State = "attention"
				c.Register = errors.Is(err, enroll.ErrUnpaired) || errors.Is(err, enroll.ErrRepair)
				c.mu.Unlock()
				c.scanWaiting(ctx, waiting)
				select {
				case <-time.After(3 * time.Second):
					continue
				case <-ctx.Done():
					return ctx.Err()
				case <-c.Wake:
					m = enroll.New(dir, HTTPClient())
					seq = 0
					continue
				}
			}
			c.mu.Lock()
			c.State = "retrying"
			c.LastError = err.Error()
			c.Register = m.PendingSignup()
			c.mu.Unlock()
			slog.Warn("identity sync failed", "code", err.Error())
			delay = max(backoff(retry), m.RetryAfter)
			c.trace("服务连接", stage+"失败，下次重试 "+time.Now().Add(delay).Format(localTime))
			retry++
		} else {
			retry = 0
		}
		select {
		case <-ctx.Done():
			return ctx.Err()
		case <-c.Wake:
			if m.PendingSignup() {
				m = enroll.New(dir, HTTPClient())
				seq = 0
				retry = 0
			} else {
				select {
				case <-ctx.Done():
					return ctx.Err()
				case <-time.After(delay):
				}
			}
		case <-time.After(delay):
		}
	}
	return ctx.Err()
}

func recoverADB(ctx context.Context, s *adb.Scanner, next *time.Time, now time.Time, start func(context.Context, int)) {
	if ctx.Err() != nil || now.Before(*next) || (s.Port != 0 && s.Port != 5037) {
		return
	}
	*next = now.Add(30 * time.Second)
	start(ctx, s.Port)
}

// Unpaired machines may discover locally, but never publish or authorize streams.
func (c *Controller) scanWaiting(ctx context.Context, s *adb.Scanner) {
	c.mu.Lock()
	s.Port, s.WiFi = c.Local.Port, c.Local.WiFi
	c.mu.Unlock()
	list, err := s.Scan(ctx)
	if err != nil {
		recoverADB(ctx, s, &c.nextRecovery, time.Now(), startPackagedADB)
	}
	c.mu.Lock()
	c.Seen = list
	c.scanReport = scanReport{lastScan: time.Now(), scanState: "ok"}
	if err != nil {
		c.scanState, c.scanReason = "error", "ADB_UNAVAILABLE"
	}
	c.mu.Unlock()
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
	return runConnected(ctx, dir, m, seq, &Controller{Dir: dir, Local: cfg})
}
func runConnected(ctx context.Context, dir string, m *enroll.Manager, seq *int64, c *Controller) error {
	c.mu.Lock()
	cfg := c.Local
	c.State = "retrying"
	c.Policy = false
	c.LastError = ""
	c.SyncError = ""
	c.Register = false
	c.defaultERP = m.Base() == "https://chen.daqiangplatform.com/tts"
	c.MaskedID = "..." + m.AgentID()[len(m.AgentID())-6:]
	c.mu.Unlock()
	defer func() {
		c.mu.Lock()
		if c.Stop != nil {
			c.stopAll()
		}
		c.Trigger = nil
		c.scanReport = scanReport{}
		c.defaultERP = false
		c.State = "disconnected"
		c.SyncError = ""
		c.mu.Unlock()
	}()
	scanner := &adb.Scanner{Port: cfg.Port, WiFi: cfg.WiFi}
	reporter := newReporter(m, scanner)
	reporter.trace = c.trace
	reporter.event = c.event
	var nextRecovery time.Time
	reporter.Scan = func(ctx context.Context) ([]adb.Device, error) {
		list, err := scanner.Scan(ctx)
		if err != nil {
			recoverADB(ctx, scanner, &nextRecovery, time.Now(), startPackagedADB)
		}
		return list, err
	}
	reporter.Seq = *seq
	worker := NewDelivery(dir, m.Base(), m.AgentID(), m.Do, reporter)
	c.mu.Lock()
	c.Trigger = worker.Trigger
	c.mu.Unlock()
	worker.Suspend = func() { c.mu.Lock(); c.Policy = false; c.mu.Unlock() }
	worker.Disconnect = func() {
		c.mu.Lock()
		c.Policy = false
		defer c.mu.Unlock()
		if c.Stop != nil {
			c.stopAll()
		}
	}
	startChannel := func() func() {
		child, stop := context.WithCancel(ctx)
		done := make(chan struct{})
		client := channel.Client{Start: func(ctx context.Context, id control.Identity, actor string, until time.Time) (channel.Device, error) {
			session, err := c.OpenStream(ctx, id, actor, until)
			if err != nil {
				return nil, err
			}
			return session.ForUpload(), nil
		}, Base: m.Base(), Epoch: m.Epoch, Authorization: m.ChannelAuthorization(), Changed: worker.Trigger, Failure: c.event, State: func(id string) {
			c.mu.Lock()
			defer c.mu.Unlock()
			c.ChannelID = id
			if id == "" {
				c.eventLocked("route.down")
			} else {
				c.eventLocked("route.up")
			}
			if id == "" && c.Stop != nil {
				c.stopAll()
			}
		}}
		base, auth := m.Base(), m.ChannelAuthorization()()
		updated := make(chan struct{})
		go func() { defer close(updated); c.updateLoop(child, base, auth) }()
		go func() { defer close(done); client.Run(child) }()
		return func() { stop(); <-done; <-updated }
	}
	stopChannel := startChannel()
	defer func() { stopChannel() }()
	worker.Pause(cfg.Paused)
	defer worker.block()
	defer func() { *seq = reporter.Seq }()
	tick := time.NewTicker(time.Second)
	defer tick.Stop()
	for {
		if m.Due() {
			stopChannel()
			if err := m.Rotate(ctx); err != nil {
				return err
			}
			stopChannel = startChannel()
		}
		now := time.Now()
		if err := worker.Step(ctx, now); err != nil {
			return m.Disable()
		}
		if err := reporter.Step(ctx, time.Now(), cfg); err != nil {
			if errors.Is(err, enroll.ErrRepair) {
				return m.Disable()
			}
			return err
		}
		c.mu.Lock()
		c.State = "connected"
		c.SyncError = reporter.syncError()
		if reporter.retries > 0 || worker.Failures > 0 || worker.failures > 0 {
			c.State = "retrying"
		}
		c.Ack, c.AckAt, c.Pending = worker.cache.LastAck, worker.cache.ReceivedAt, len(worker.cache.Pending)
		c.Verified = worker.verified
		c.Policy = worker.verified && worker.Current.Payload.RemoteAllowed && c.Pending == 0
		c.Seen = reporter.Seen
		c.scanReport = reporter.scanReport
		if c.Local.Version != cfg.Version {
			c.pendingReport()
		}
		c.updateTargets(scanner.Targets)
		c.Last = reporter.LastReport
		c.Applied = reporter.Applied
		c.Target = reporter.Target
		c.Next = worker.Next
		c.Presence = int(reporter.Interval / time.Second)
		c.Poll = worker.Current.Payload.PollSeconds
		if c.Poll == 0 {
			c.Poll = 60
		}
		c.mu.Unlock()
		if reporter.Sync {
			worker.Trigger()
			reporter.Sync = false
		}
		select {
		case <-ctx.Done():
			return ctx.Err()
		case <-c.Wake:
			c.mu.Lock()
			cfg = c.Local
			c.mu.Unlock()
			worker.Pause(cfg.Paused)
			scanner.Port = cfg.Port
			scanner.WiFi = cfg.WiFi
			reporter.Next = time.Time{}
		case <-tick.C:
		}
	}
}
