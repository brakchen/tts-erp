package tray

import "testing"

func TestStatus(t *testing.T) {
	for s, want := range map[Status]string{{}: "服务未连接", {State: "connected"}: "已连接", {State: "retrying"}: "网络重试中", {State: "connected", Paused: true}: "已暂停", {State: "connected", Paused: true, ActiveSession: "TEST_sid"}: "远控中"} {
		if s.Label() != want {
			t.Fatal(want)
		}
	}
	for _, origin := range []string{"https://example.invalid", "file://evil", "about:blank#x"} {
		if trusted(origin) {
			t.Fatal(origin)
		}
	}
}
