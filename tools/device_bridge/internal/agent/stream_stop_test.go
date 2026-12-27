package agent

import (
	"encoding/json"
	"strconv"
	"testing"
	"time"

	"github.com/brakchen/tts-erp/tools/device_bridge/internal/adb"
	"github.com/brakchen/tts-erp/tools/device_bridge/internal/control"
	"github.com/brakchen/tts-erp/tools/device_bridge/internal/localapi"
)

func TestLocalDisconnectBlocksOnlyStoppedSID(t *testing.T) {
	c := &Controller{
		State: "connected", Policy: true,
		Seen:    []adb.Device{{Serial: "TEST01", State: "device"}},
		targets: map[string]string{"TEST01": "INVALID TARGET"}, // pin fails before any ADB connection.
		slots:   make(map[string]*streamSlot),
	}
	disconnect := func(sid string) {
		t.Helper()
		args, _ := json.Marshal(map[string]string{"sid": sid})
		if _, err := c.handle(t.Context(), localapi.Request{Op: "disconnect", Args: args}); err != nil {
			t.Fatal(err)
		}
	}
	open := func(sid, want string) {
		t.Helper()
		id := control.Identity{SID: sid, Serial: "TEST01", StreamID: "NEWSTREAM"}
		if _, err := c.OpenStream(t.Context(), id, "TEST", time.Now().Add(time.Minute)); err == nil || err.Error() != want {
			t.Fatalf("OpenStream(%s) = %v, want %s", sid, err, want)
		}
	}
	disconnect("UNKNOWN")
	if len(c.streamEnds) != 0 {
		t.Fatal("unrecognized local SID allocated a record")
	}
	c.slots["TEST01"] = &streamSlot{SID: "ACTIVE", Serial: "TEST01", stop: func(sid string) {
		if !c.streamEnds[sid].local {
			t.Fatal("stop must be recorded before cancellation")
		}
		c.rememberEnd(sid, false)
		delete(c.slots, "TEST01")
		c.projectSlot()
	}}
	c.projectSlot()
	disconnect("ACTIVE")
	open("ACTIVE", "CONTROL_DENIED")
	open("OTHER", "CONTROL_UNAVAILABLE")
	if !c.recentStream("OTHER", time.Now()) {
		t.Fatal("network loss not recorded for retry")
	}
	open("OTHER", "CONTROL_UNAVAILABLE")
	// A delayed tray click must still win after the old slot has gone.
	disconnect("OTHER")
	open("OTHER", "CONTROL_DENIED")
	open("ACTIVE", "CONTROL_DENIED")
	c.streamEnds["ACTIVE"] = streamEnd{until: time.Now(), local: true}
	open("ACTIVE", "CONTROL_UNAVAILABLE")
	open("OTHER", "CONTROL_DENIED")

	// Exhaustion cannot evict the local stop. Expired records free slots
	// on the next open without background timers.
	end := time.Now().Add(time.Minute)
	for n := 0; len(c.streamEnds) < maxStreamHistory; n++ {
		c.streamEnds[strconv.Itoa(n)] = streamEnd{until: end, local: true}
	}
	open("NEXT", "CONTROL_DENIED")
	c.streamEnds["0"] = streamEnd{until: time.Now()}
	open("NEXT", "CONTROL_UNAVAILABLE")
	open("OTHER", "CONTROL_DENIED")
	if len(c.streamEnds) != maxStreamHistory {
		t.Fatal("unexpected history size", len(c.streamEnds))
	}
}
