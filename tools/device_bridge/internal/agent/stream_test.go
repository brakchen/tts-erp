package agent

import (
	"github.com/brakchen/tts-erp/tools/device_bridge/internal/adb"
	"testing"
)

func TestStreamGate(t *testing.T) {
	for _, cause := range []string{"pause", "disabled", "policy", "unplug", "switched", "network"} {
		c := Controller{State: "connected", Policy: true, Local: Local{Managed: map[string]bool{"TEST01": true}}, Seen: []adb.Device{{Serial: "TEST01", State: "device"}}, SID: "TEST", Serial: "TEST01"}
		targets := map[string]string{"TEST01": "TEST01"}
		c.updateTargets(targets)
		if !c.allowed("TEST01") || c.allowed("TEST02") {
			t.Fatal("gate")
		}
		stopped := false
		c.Stop = func(sid string) { stopped = sid == "TEST" }
		switch cause {
		case "pause":
			c.Local.Paused = true
		case "disabled":
			c.Local.Managed["TEST01"] = false
		case "policy":
			c.Policy = false
		case "unplug":
			delete(targets, "TEST01")
		case "switched":
			targets["TEST01"] = "192.168.1.2:5555"
		case "network":
			c.State = "retrying"
		}
		c.updateTargets(targets)
		if !stopped {
			t.Fatal(cause)
		}
	}
}

func TestAutoRemoteGate(t *testing.T) {
	c := Controller{State: "connected", Policy: true, Seen: []adb.Device{{Serial: "TEST0101", State: "device"}}, targets: map[string]string{"TEST0101": "TEST0101"}}
	if !c.allowed("TEST0101") {
		t.Fatal("automatic access missing")
	}
	c.Local.Managed = map[string]bool{"TEST0101": false}
	if c.allowed("TEST0101") {
		t.Fatal("manual deny ignored")
	}
	c.Local.Managed = nil
	c.Local.Aliases = map[string]string{"TEST0101": "TEST_excluded"}
	if c.allowed("TEST0101") {
		t.Fatal("excluded device enabled")
	}
}
