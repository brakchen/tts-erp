package agent

import (
	"context"
	"errors"
	"maps"
	"time"

	"github.com/brakchen/tts-erp/tools/device_bridge/internal/control"
)

func (c *Controller) allowed(serial string) bool {
	return c.streamBlock(serial) == ""
}

func (c *Controller) streamBlock(serial string) string {
	switch {
	case time.Now().Before(c.update.maintenance):
		return "stream.updating"
	case c.State != "connected" || !c.Policy:
		return "stream.policy"
	case c.Local.Paused:
		return "stream.blocked"
	case c.targets[serial] == "":
		return "stream.offline"
	}
	selected, _ := c.Local.reporting(c.Seen)
	if !selected[serial] {
		return "stream.blocked"
	}
	for _, device := range c.Seen {
		if device.Serial == serial {
			if device.State != "device" {
				return "stream.offline"
			}
			return ""
		}
	}
	return "stream.offline"
}

func (c *Controller) updateTargets(targets map[string]string) {
	before := c.targets
	old := before[c.Serial]
	c.targets = maps.Clone(targets)
	if len(c.slots) > 0 {
		for serial, slot := range c.slots {
			reason := c.streamBlock(serial)
			if reason == "" && before[serial] != targets[serial] {
				reason = "stream.changed"
			}
			if reason != "" {
				c.eventLocked(reason, slot.attempt)
				slot.stop(slot.SID)
			}
		}
		return
	}
	if c.Stop != nil && (old != targets[c.Serial] || !c.allowed(c.Serial)) {
		c.Stop(c.SID)
	}
}

type streamSlot struct {
	SID     string `json:"sid"`
	Serial  string `json:"serial"`
	Actor   string `json:"actor"`
	ctx     context.Context
	stop    func(string)
	attempt int
}

func (c *Controller) stopAll() {
	if len(c.slots) == 0 && c.Stop != nil {
		c.Stop(c.SID)
		return
	}
	for _, slot := range c.slots {
		slot.stop(slot.SID)
	}
}

// Keep the single-session status fields for older trays.
func (c *Controller) projectSlot() {
	c.SID, c.Serial, c.Actor, c.Stop = "", "", "", nil
	for _, s := range c.slots {
		c.SID, c.Serial, c.Actor, c.Stop = s.SID, s.Serial, s.Actor, s.stop
		break
	}
}

// OpenStream reserves the slot before ADB initialization. A local stop cancels
// both pending opens and active input. Only the owning attempt can clear it.
func (c *Controller) OpenStream(parent context.Context, id control.Identity, actor string, until time.Time) (*control.Session, error) {
	c.mu.Lock()
	c.streamCount++
	attempt, start := c.streamCount, time.Now()
	if old := c.slots[id.Serial]; old != nil && old.ctx != nil && old.ctx.Err() != nil {
		old.stop(old.SID)
	}
	reason := c.streamBlock(id.Serial)
	maps.DeleteFunc(c.streamEnds, func(_ string, end streamEnd) bool { return !start.Before(end.until) })
	if c.slots[id.Serial] != nil {
		reason = "stream.busy"
	} else if id.SID == "" || id.StreamID == "" || time.Until(until) <= 0 || time.Until(until) > 90*time.Second {
		reason = "stream.identity"
	} else if c.streamEnds[id.SID].local {
		reason = "stream.local"
	} else if len(c.streamEnds)+len(c.slots) >= maxStreamHistory && !c.recentStream(id.SID, start) {
		// Reserve a record for every accepted slot. Never evict a live
		// local stop to make room for a new session.
		reason = "stream.busy"
	}
	if reason != "" {
		c.eventLocked(reason, attempt)
		c.mu.Unlock()
		return nil, errors.New("CONTROL_DENIED")
	}
	c.eventLocked("stream.request", attempt)
	ctx, cancel := context.WithCancel(parent)
	if c.slots == nil {
		c.slots = map[string]*streamSlot{}
	}
	slot := &streamSlot{ctx: ctx, SID: id.SID, Serial: id.Serial, Actor: actor, attempt: attempt}
	c.update.idleSince = time.Now()
	c.slots[id.Serial] = slot
	var session *control.Session
	ready := false
	slot.stop = func(sid string) {
		if sid != id.SID || slot != c.slots[id.Serial] {
			return
		}
		cancel()
		if session != nil {
			session.Close()
			if ready {
				if sent := session.DirectKiB(); sent > 0 {
					c.eventLocked("stream.direct", attempt, sent)
				}
				if skipped := session.SkippedPackets(); skipped > 0 {
					c.eventLocked("stream.skipped", attempt, skipped)
				}
				if kib, keys, peak := session.UploadStats(); keys > 0 {
					c.eventLocked("stream.upload", attempt, kib, keys, peak)
				}
				c.eventLocked("stream.finish", attempt, int(time.Since(start)/time.Second), session.FrameCount())
			}
		}
		c.rememberEnd(sid, false)
		delete(c.slots, id.Serial)
		c.projectSlot()
	}
	c.projectSlot()
	port, targets := c.Local.Port, c.targets
	lowBandwidth := c.recentStream(id.SID, start)
	if lowBandwidth {
		c.eventLocked("stream.reduced", attempt)
	}
	c.mu.Unlock()
	opened, err := control.Open(ctx, port, id.Serial, targets, lowBandwidth)
	c.mu.Lock()
	defer c.mu.Unlock()
	session = opened
	if err == nil {
		err = session.Bind(id, until)
	}
	if err != nil || ctx.Err() != nil || !c.allowed(id.Serial) || slot != c.slots[id.Serial] {
		var stage *control.OpenError
		switch {
		case ctx.Err() != nil || slot != c.slots[id.Serial]:
			c.eventLocked("stream.cancel", attempt)
		case errors.As(err, &stage):
			c.eventLocked("stream."+stage.Stage, attempt)
		case err != nil:
			c.eventLocked("stream.bind", attempt)
		default:
			c.eventLocked("stream.changed", attempt)
		}
		cancel()
		if session != nil {
			session.Close()
		}
		if slot == c.slots[id.Serial] {
			slot.stop(id.SID)
		}
		return nil, errors.New("CONTROL_UNAVAILABLE")
	}
	ready = true
	c.eventLocked("stream.ready", attempt, int(time.Since(start).Milliseconds()))
	go func() {
		<-session.Done()
		c.mu.Lock()
		defer c.mu.Unlock()
		if slot == c.slots[id.Serial] {
			slot.stop(id.SID)
		}
	}()
	return session, nil
}
