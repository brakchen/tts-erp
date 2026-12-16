package agent

import (
	"context"
	"crypto/sha256"
	"encoding/json"
	"errors"
	"fmt"
	"github.com/brakchen/tts-erp/tools/device_bridge/internal/agentconfig"
	"github.com/brakchen/tts-erp/tools/device_bridge/internal/credential"
	"github.com/brakchen/tts-erp/tools/device_bridge/internal/enroll"
	"log/slog"
	"time"
)

type Receipt struct {
	ID      string `json:"requestId"`
	Target  int64  `json:"targetVersion"`
	Applied int64  `json:"appliedVersion"`
	Result  string `json:"result"`
	Reason  string `json:"reasonCode,omitempty"`
}
type Cache struct {
	LastAck             Receipt
	ReceivedAt          time.Time
	Base, AgentID, ETag string
	Revision            agentconfig.Revision
	Pending             []Receipt
}
type Delivery struct {
	*agentconfig.Worker
	cache            Cache
	reporter         *Reporter
	verified, paused bool
	ackNext          time.Time
	failures         int
	Save             func(Cache) error
	Prepare          func(agentconfig.Revision) error
	Disconnect       func()
	Suspend          func()
	dirty            bool
}

func NewDelivery(dir, base, id string, do agentconfig.Request, r *Reporter) *Delivery {
	name := fmt.Sprintf("policy-%x.dat", sha256.Sum256([]byte(base+"\x00"+id)))
	d := &Delivery{Worker: agentconfig.NewWorker(do), reporter: r, cache: Cache{Base: base, AgentID: id}}
	d.Save = func(c Cache) error { return credential.Save(dir, name, c) }
	var c Cache
	if credential.Load(dir, name, &c) == nil && c.Base == base && c.AgentID == id {
		// A first rejected candidate has no applied revision or ETag yet.
		if c.Revision.Version == 0 && c.ETag == "" {
			d.cache = c
		}

		raw, _ := json.Marshal(c.Revision)
		if _, err := agentconfig.Decode(raw); err == nil && c.ETag != "" {
			d.cache = c
			d.Current = c.Revision
			d.ETag = c.ETag
			r.Interval = time.Duration(c.Revision.Payload.PresenceSeconds) * time.Second
			r.Applied = c.Revision.Version
		}
	}
	d.Trigger()
	return d
}
func (d *Delivery) Remote() bool {
	return !d.paused && d.verified && d.Current.Payload.RemoteAllowed && len(d.cache.Pending) == 0
}
func (d *Delivery) block() {
	d.verified = false
	if d.Disconnect != nil {
		d.Disconnect()
	}
}
func (d *Delivery) Pause(value bool) {
	d.paused = value
	if value && d.Disconnect != nil {
		d.Disconnect()
	}
}

func (d *Delivery) apply(now time.Time, rev agentconfig.Revision, etag string) error {
	if !rev.Payload.RemoteAllowed {
		d.block()
	} else if d.Suspend != nil {
		d.Suspend()
	}
	if d.Prepare != nil && d.Prepare(rev) != nil {
		return errors.New("SCHEDULE_FAILED")
	}
	interval := time.Duration(rev.Payload.PresenceSeconds) * time.Second
	next := d.cache
	next.Revision = rev
	next.ETag = etag
	next.Pending = append(next.Pending, Receipt{ID: enroll.ID(), Target: rev.Version, Applied: rev.Version, Result: "applied"})
	if err := d.Save(next); err != nil {
		return errors.New("CACHE_WRITE_FAILED")
	}
	// One worker owns the scheduler. Nothing below this point can fail.
	d.cache = next
	d.dirty = false
	d.reporter.Interval = interval
	d.reporter.Applied = rev.Version
	if !d.reporter.LastReport.IsZero() {
		// Publication must never postpone an already scheduled heartbeat.
		due := now.Add(interval)
		if d.reporter.Next.After(due) {
			d.reporter.Next = due
		}
	}
	return nil
}

func (d *Delivery) checkpoint() {
	d.dirty = d.Save(d.cache) != nil
	if d.dirty {
		slog.Warn("receipt checkpoint not saved")
	}
}
func (d *Delivery) Step(ctx context.Context, now time.Time) error {
	if d.dirty {
		d.checkpoint()
	}
	if d.Due(now) {
		res, err := d.Worker.Step(ctx, now, func(rev agentconfig.Revision, tag string) error { return d.apply(now, rev, tag) }, backoff)
		d.reporter.result("配置拉取", res, err, d.Retry)
		if err != nil {
			d.block()
			if res.Status == 401 || res.Status == 403 {
				return enroll.ErrRepair
			}
			if d.Candidate > d.Current.Version {
				reason := "INVALID_POLICY"
				if err.Error() == "CACHE_WRITE_FAILED" || err.Error() == "SCHEDULE_FAILED" {
					reason = err.Error()
				}
				pending := d.cache.Pending
				if len(pending) == 0 || pending[len(pending)-1].Target != d.Candidate || pending[len(pending)-1].Reason != reason {
					d.cache.Pending = append(pending, Receipt{ID: enroll.ID(), Target: d.Candidate, Applied: d.Current.Version, Result: "rejected", Reason: reason})
					d.checkpoint()
				}
			}
			slog.Warn("configuration not applied", "status", res.Status)
		} else {
			d.verified = true
			if d.reporter.trace != nil {
				d.reporter.trace("策略验证", fmt.Sprintf("已应用 v%d，服务器允许远控 %t，心跳间隔 %d 秒", d.Current.Version, d.Current.Payload.RemoteAllowed, d.Current.Payload.PresenceSeconds))
			}
		}
	}
	if len(d.cache.Pending) == 0 || now.Before(d.ackNext) {
		return nil
	}
	ack := d.cache.Pending[0]
	var reply struct {
		ReceivedAt    time.Time
		TargetVersion int64
	}
	res, err := d.Do(ctx, "/me/config-acks", "", ack, &reply)
	if res.Status == 401 || res.Status == 403 {
		d.reporter.result("配置回执", res, enroll.ErrRepair, time.Time{})
		d.block()
		return enroll.ErrRepair
	}
	if err != nil || res.Status != 200 || reply.ReceivedAt.IsZero() || reply.TargetVersion != ack.Target {
		d.ackNext = now.Add(max(backoff(d.failures), res.RetryAfter))
		if err == nil {
			err = errors.New("INVALID_RESPONSE")
		}
		d.reporter.result("配置回执", res, err, d.ackNext)
		d.failures++
		return nil
	}
	d.reporter.result("配置回执", res, nil, time.Time{})
	d.cache.LastAck, d.cache.ReceivedAt = ack, reply.ReceivedAt
	d.cache.Pending = d.cache.Pending[1:]
	d.failures = 0
	d.ackNext = time.Time{}
	d.checkpoint()
	return nil
}
