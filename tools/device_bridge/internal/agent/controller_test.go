package agent

import (
	"context"
	"encoding/json"
	"github.com/brakchen/tts-erp/tools/device_bridge/internal/localapi"
	"os"
	"strings"
	"testing"
)

func TestLocalChanges(t *testing.T) {
	dir := t.TempDir()
	os.Chmod(dir, 0700)
	c := &Controller{Dir: dir}
	call := func(s string) (any, error) {
		var r localapi.Request
		if json.Unmarshal([]byte(s), &r) != nil {
			t.Fatal("request")
		}
		return c.handle(context.Background(), r)
	}
	update := `{"op":"device.set","expectedVersion":0,"args":{"serial":"TESTPHONE01","alias":"TEST_one","managed":true,"remoteAllowed":false}}`
	if _, err := call(strings.Replace(update, "false", "true", 1)); err == nil || err.Error() != "POLICY_DISABLED" || c.Local.Version != 0 {
		t.Fatal("remote escalation")
	}
	if _, err := call(update); err != nil {
		t.Fatal(err)
	}
	if _, err := call(update); err == nil || err.Error() != "LOCAL_VERSION_CONFLICT" {
		t.Fatal(err)
	}
	if _, err := call(`{"op":"pause","expectedVersion":1}`); err != nil || !c.Local.Paused {
		t.Fatal(err)
	}
	if _, err := call(`{"op":"settings.set","expectedVersion":2,"args":{"wifi":["127.0.0.1"]}}`); err == nil {
		t.Fatal("untrusted address")
	}
	if _, err := call(`{"op":"diagnose","args":{"path":"TEST_private"}}`); err == nil {
		t.Fatal("arbitrary output")
	}
	if _, err := call(`{"op":"diagnose"}`); err != nil {
		t.Fatal(err)
	}
	data, e := os.ReadFile(dir + "/diagnostics.json")
	if e != nil || strings.Contains(string(data), "TESTPHONE01") {
		t.Fatal("export")
	}
	closed := false
	c.Serial = "TESTPHONE01"
	c.SID = "TEST_sid"
	c.Stop = func(s string) { closed = s == "TEST_sid" }
	c.Wake = make(chan struct{}, 1)
	if _, err := call(`{"op":"device.set","expectedVersion":2,"args":{"serial":"TESTPHONE01","alias":"TEST_one","managed":false,"remoteAllowed":false}}`); err != nil || !closed || len(c.Local.Managed) != 0 || len(c.Wake) != 1 {
		t.Fatal("unmanage", err)
	}
	if _, managed := c.Local.access("TESTPHONE01", "device"); managed {
		t.Fatal("excluded phone automatically rejoined")
	}
}
