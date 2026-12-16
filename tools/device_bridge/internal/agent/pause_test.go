package agent

import (
	"encoding/json"
	"github.com/brakchen/tts-erp/tools/device_bridge/internal/localapi"
	"testing"
)

func TestReviewPause(t *testing.T) {
	stopped := false
	c := Controller{Dir: privateTestDir(t), State: "connected", Serial: "TEST01", SID: "running", Local: Local{Managed: map[string]bool{"TEST01": true}}, Stop: func(string) { stopped = true }}
	status, _ := c.handle(t.Context(), localapi.Request{Op: "status", ID: "tray_pause_status"})
	v := status.(map[string]any)["localVersion"].(int64)
	args, _ := json.Marshal(map[string]any{"serial": "TEST01", "alias": "alias1", "managed": true, "remoteAllowed": true})
	_, err := c.handle(t.Context(), localapi.Request{Op: "device.set", Args: args, Version: &v})
	if err != nil {
		t.Fatal(err)
	}
	_, err = c.handle(t.Context(), localapi.Request{ID: "tray_pause", Op: "pause", Version: &v})
	if err != nil || !stopped || !c.Local.Paused {
		t.Fatal(err)
	}
	t.Log("res", err, "paused", c.Local.Paused, "active", c.SID != "")
}
