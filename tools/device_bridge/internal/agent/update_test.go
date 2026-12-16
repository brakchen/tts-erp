package agent

import (
	"context"
	"github.com/brakchen/tts-erp/tools/device_bridge/internal/localapi"
	"github.com/brakchen/tts-erp/tools/device_bridge/internal/updates"
	"testing"
	"time"
)

func TestUpdateClaim(t *testing.T) {
	c := Controller{State: "connected"}
	claim := func() bool {
		_, e := c.handle(context.Background(), localapi.Request{Op: "update.claim"})
		return e == nil
	}
	c.update.ready = &updates.Envelope{}
	c.update.idleSince = time.Now().Add(-2 * time.Minute)
	c.update.claim = func(context.Context) bool { return false }
	if claim() {
		t.Fatal("withdrawn")
	}
	c.update.claim = func(context.Context) bool { c.mu.Lock(); defer c.mu.Unlock(); c.SID = "opening"; return true }
	if claim() {
		t.Fatal("session started during prepare")
	}
	c.SID = ""
	c.update.claim = func(context.Context) bool { return true }
	if !claim() || claim() || c.idle(time.Now()) {
		t.Fatal("maintenance must exclude concurrent claims")
	}
	if _, e := c.handle(context.Background(), localapi.Request{Op: "pause"}); e == nil || e.Error() != "AGENT_UPDATING" {
		t.Fatal("configuration changed during activation")
	}
}
