package tray

import (
	"github.com/brakchen/tts-erp/tools/device_bridge/internal/localapi"
	"os"
	"strings"
	"testing"
)

// Opt-in and read-only: render the actual installed service's three snapshots.
func TestInstalledServiceWindow(t *testing.T) {
	if os.Getenv("TTS_AGENT_TRAY_LIVE") != "1" {
		t.Skip("requires local Windows service")
	}
	p := hiddenPanel(t, 96)
	p.send = func(r localapi.Request) {
		switch r.Op {
		case "status", "devices", "config.show":
		default:
			t.Fatal("unexpected request", r.Op)
		}
		data, err := localapi.Call(t.Context(), r)
		if err != nil {
			if err.Error() == "FORBIDDEN" {
				p.fail("FORBIDDEN")
				return
			}
			t.Fatal(r.Op, err)
		}
		p.reply(data)
	}
	p.start()
	if !p.online && strings.Contains(p.text("feedback"), "TtsDeviceAgentUsers") {
		t.Log("permission denial rendered; live snapshot unavailable")
		return
	}
	if !p.online || p.op != "" || p.state.State == "" || p.cfg.ADBPort <= 0 {
		t.Fatal("invalid service snapshot", p.text("feedback"))
	}
	if len(p.devices) > 0 && p.deviceIndex() < 0 {
		t.Fatal("no selected device")
	}
	t.Logf("native view: %d devices, %d sessions", len(p.devices), len(p.sessions))
}
