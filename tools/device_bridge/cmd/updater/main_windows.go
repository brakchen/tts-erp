// Fixed scheduled task. No URL, target directory or executable
// name is accepted from the caller. ProgramData is untrusted input.
package main

import (
	"bytes"
	"context"
	"encoding/json"
	"io"
	"os"
	"path/filepath"
	"strings"
	"time"

	"github.com/brakchen/tts-erp/tools/device_bridge/internal/enroll"
	"github.com/brakchen/tts-erp/tools/device_bridge/internal/localapi"
	"github.com/brakchen/tts-erp/tools/device_bridge/internal/updates"
	"golang.org/x/sys/windows"
	"golang.org/x/sys/windows/registry"
	"golang.org/x/sys/windows/svc"
	"golang.org/x/sys/windows/svc/mgr"
)

const name = "TtsDeviceAgent"

type status struct {
	ClientVersion, State, AgentID string
	LocalVersion                  int64
	Paused, Register              bool
}

func call(op string, dest any) bool {
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	raw, e := localapi.Call(ctx, localapi.Request{ID: "updater", Op: op})
	var reply struct{ Data json.RawMessage }
	return e == nil && json.Unmarshal(raw, &reply) == nil && len(reply.Data) > 0 && string(reply.Data) != "null" && json.Unmarshal(reply.Data, dest) == nil
}
func version(dir string) string {
	b, _ := os.ReadFile(filepath.Join(dir, "VERSION"))
	return strings.TrimSpace(string(b))
}
func healthy(s *mgr.Service, dir string, j updates.Journal) bool {
	var state status
	st, e := s.Query()
	if e != nil || st.State != svc.Running || st.ProcessId == 0 {
		return false
	}
	p, e := windows.OpenProcess(windows.PROCESS_QUERY_LIMITED_INFORMATION, false, st.ProcessId)
	if e != nil {
		return false
	}
	defer windows.CloseHandle(p)
	buf := make([]uint16, 1024)
	n := uint32(len(buf))
	if windows.QueryFullProcessImageName(p, 0, &buf[0], &n) != nil || !strings.EqualFold(windows.UTF16ToString(buf), filepath.Join(dir, "agent.exe")) {
		return false
	}
	return call("status", &state) && !state.Register && state.AgentID == j.AgentID && state.ClientVersion == version(dir) && state.LocalVersion == j.LocalVersion && state.Paused == j.Paused
}
func activate(s *mgr.Service, dir string, j updates.Journal) bool {
	st, e := s.Query()
	if e != nil {
		return false
	}
	if st.State != svc.Stopped {
		if st.State != svc.StopPending {
			if _, e = s.Control(svc.Stop); e != nil {
				return false
			}
		}
		until := time.Now().Add(15 * time.Second)
		for st.State != svc.Stopped {
			if time.Now().After(until) {
				return false
			}
			time.Sleep(300 * time.Millisecond)
			st, e = s.Query()
			if e != nil {
				return false
			}
		}
	}
	exe := windows.StringToUTF16Ptr("\"" + filepath.Join(dir, "agent.exe") + "\"")
	if windows.ChangeServiceConfig(s.Handle, windows.SERVICE_NO_CHANGE, windows.SERVICE_NO_CHANGE, windows.SERVICE_NO_CHANGE, exe, nil, nil, nil, nil, nil, nil) != nil || s.Start() != nil {
		return false
	}
	until := time.Now().Add(50 * time.Second)
	good := 0
	for time.Now().Before(until) {
		time.Sleep(time.Second)
		if healthy(s, dir, j) {
			good++
		} else {
			good = 0
		}
		if good >= 5 {
			return true
		}
	}
	return false
}
func login(dir string) bool {
	key, e := registry.OpenKey(registry.LOCAL_MACHINE, "SYSTEM\\CurrentControlSet\\Services\\"+name, registry.QUERY_VALUE)
	if e != nil {
		return false
	}
	defer key.Close()
	disabled, _, e := key.GetIntegerValue("TrayLoginDisabled")
	if e != nil {
		return false
	}
	if disabled != 0 {
		return true
	}
	run, e := registry.OpenKey(registry.LOCAL_MACHINE, "SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\Run", registry.SET_VALUE)
	if e != nil {
		return false
	}
	defer run.Close()
	return run.SetStringValue(name, "\""+filepath.Join(dir, "tray.exe")+"\" --background") == nil
}
func main() {
	bind := len(os.Args) == 2 && os.Args[1] == "--bind"
	manager, e := mgr.Connect()
	if e != nil {
		os.Exit(1)
	}
	defer manager.Disconnect()
	s, e := manager.OpenService(name)
	if e != nil {
		os.Exit(1)
	}
	defer s.Close()
	cfg, e := s.Config()
	if e != nil || !strings.EqualFold(cfg.ServiceStartName, "NT SERVICE\\"+name) {
		os.Exit(1)
	}
	current := filepath.Dir(strings.Trim(cfg.BinaryPathName, "\""))
	root := filepath.Dir(filepath.Dir(current))
	if !strings.EqualFold(filepath.Dir(current), filepath.Join(root, "versions")) {
		os.Exit(1)
	}
	release, ok := holdRoot(root, bind)
	if !ok {
		os.Exit(1)
	}
	defer release()
	if bind {
		return
	}
	lock, e := windows.CreateFile(windows.StringToUTF16Ptr(filepath.Join(root, "update.lock")), windows.GENERIC_WRITE, 0, nil, windows.OPEN_ALWAYS, windows.FILE_ATTRIBUTE_NORMAL, 0)
	if e != nil {
		return
	}
	defer windows.CloseHandle(lock)
	j, e := updates.Read(root)
	if e != nil && !os.IsNotExist(e) {
		return
	}
	recovering := e == nil && (j.Result == "" || j.Result == "恢复失败")
	var pending updates.Envelope
	if !recovering && !call("update.pending", &pending) {
		return
	}

	activateDir := func(dir string, j updates.Journal) bool {
		if dir == j.Previous && healthy(s, dir, j) {
			return login(dir)
		}
		return activate(s, dir, j) && login(dir)
	}
	if recovering {
		if current != j.Target && current != j.Previous {
			return
		}
		if j.Result == "恢复失败" {
			if st, err := s.Query(); err != nil || st.State != svc.Stopped {
				return
			}
		}
		j.Recover(root, activateDir)
		return
	}
	if _, e = os.Stat(filepath.Join(current, "SHA256SUMS.p7s")); e != nil {
		return
	}
	m, e := pending.Verify(version(current))
	if e != nil || m.Sequence <= j.Sequence {
		return
	}
	cache, e := os.OpenRoot(filepath.Join(os.Getenv("ProgramData"), name))
	if e != nil {
		return
	}
	defer cache.Close()
	f, e := cache.Open(m.SHA256 + ".zip")
	if e != nil {
		return
	}
	b, e := io.ReadAll(io.LimitReader(f, m.Size+1))
	f.Close()
	if e != nil || !m.Valid(b) {
		return
	}
	next := filepath.Join(root, "versions", m.Version+"-"+strings.ReplaceAll(enroll.ID(), "-", ""))
	var state status
	if !call("status", &state) || state.AgentID == "" || state.ClientVersion != version(current) {
		return
	}
	j = updates.Journal{Previous: current, Target: next, Sequence: m.Sequence, ID: enroll.ID(), AgentID: state.AgentID, LocalVersion: state.LocalVersion, Paused: state.Paused}
	if m.Extract(b, next) != nil {
		j.Result = "安装失败"
		j.Save(root)
		return
	}
	var confirmed struct {
		Release      updates.Envelope
		LocalVersion int64
		Paused       bool
		AgentID      string
	}
	if !call("update.claim", &confirmed) || !bytes.Equal(confirmed.Release.Body, pending.Body) || confirmed.AgentID != state.AgentID {
		os.RemoveAll(next)
		return
	}
	j.LocalVersion, j.Paused = confirmed.LocalVersion, confirmed.Paused
	j.Switch(root, activateDir)
}
