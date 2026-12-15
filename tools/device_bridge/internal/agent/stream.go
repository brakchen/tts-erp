package agent

import (
	"context"
	"errors"
	"maps"
	"time"

	"github.com/brakchen/tts-erp/tools/device_bridge/internal/control"
)

func (c *Controller) allowed(serial string) bool {
	if c.State != "connected" || !c.Policy || c.Local.Paused || !c.Local.Managed[serial] || c.targets[serial] == "" {
		return false
	}
	for _, device := range c.Seen {
		if device.Serial == serial {
			return device.State == "device"
		}
	}
	return false
}

func (c *Controller) updateTargets(targets map[string]string) {
	old := c.targets[c.Serial]
	c.targets = maps.Clone(targets)
	if c.Stop != nil && (old != targets[c.Serial] || !c.allowed(c.Serial)) {
		c.Stop(c.SID)
	}
}

// OpenStream reserves the slot before ADB initialization. A local stop cancels
// both pending opens and active input. Only the owning attempt can clear it.
func (c *Controller) OpenStream(parent context.Context, id control.Identity, actor string, until time.Time) (*control.Session, error) {
	c.mu.Lock()
	if c.Stop != nil || !c.allowed(id.Serial) || id.SID == "" || id.StreamID == "" || time.Until(until) <= 0 || time.Until(until) > 90*time.Second {
		c.mu.Unlock()
		return nil, errors.New("CONTROL_DENIED")
	}
	ctx, cancel := context.WithCancel(parent)
	c.SID, c.Serial, c.Actor = id.SID, id.Serial, actor
	c.attempt++
	attempt := c.attempt
	var session *control.Session
	c.Stop = func(sid string) {
		if sid != id.SID || attempt != c.attempt {
			return
		}
		cancel()
		if session != nil {
			session.Close()
		}
		c.SID, c.Serial, c.Actor, c.Stop = "", "", "", nil
	}
	port, targets := c.Local.Port, c.targets
	c.mu.Unlock()
	opened, err := control.Open(ctx, port, id.Serial, targets)
	c.mu.Lock()
	defer c.mu.Unlock()
	session = opened
	if err == nil {
		err = session.Bind(id, until)
	}
	if err != nil || ctx.Err() != nil || !c.allowed(id.Serial) || attempt != c.attempt {
		cancel()
		if session != nil {
			session.Close()
		}
		if attempt == c.attempt && c.Stop != nil {
			c.Stop(id.SID)
		}
		return nil, errors.New("CONTROL_UNAVAILABLE")
	}
	go func() {
		<-session.Done()
		c.mu.Lock()
		defer c.mu.Unlock()
		if attempt == c.attempt && c.Stop != nil {
			c.Stop(id.SID)
		}
	}()
	return session, nil
}
