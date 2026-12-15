package agent

import (
	"github.com/brakchen/tts-erp/tools/device_bridge/internal/adb"
	"testing"
)

func TestMultipleSlots(t *testing.T) {
	c := Controller{slots: map[string]*streamSlot{}, State: "connected", Policy: true, Local: Local{Managed: map[string]bool{}}, targets: map[string]string{}}
	for _, k := range []string{"TEST01", "TEST02"} {
		c.Local.Managed[k] = true
		c.targets[k] = k
		c.Seen = append(c.Seen, adb.Device{Serial: k, State: "device"})
		c.slots[k] = &streamSlot{Serial: k, SID: k, stop: func(string) { delete(c.slots, k); c.projectSlot() }}
	}
	c.projectSlot()
	c.updateTargets(map[string]string{"TEST02": "TEST02"})
	if len(c.slots) != 1 || c.Serial != "TEST02" {
		t.Fatal(c.sessionList())
	}
	c.stopAll()
	if len(c.slots) != 0 {
		t.Fatal(c.sessionList())
	}
}
