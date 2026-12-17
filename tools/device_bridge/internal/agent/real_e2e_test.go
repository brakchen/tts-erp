package agent

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"os"
	"path/filepath"
	"strconv"
	"sync"
	"testing"
	"time"

	"github.com/brakchen/tts-erp/tools/device_bridge/internal/enroll"
)

type proxyConn struct {
	client, upstream net.Conn
}

type adbProxy struct {
	target string
	fail   string
	port   int
	mu     sync.Mutex
	ln     net.Listener
	conns  map[*proxyConn]struct{}
	stop   chan struct{}
}

func startADBProxy(port int, targetPort int, fail string) (*adbProxy, error) {
	p := &adbProxy{
		target: net.JoinHostPort("127.0.0.1", strconv.Itoa(targetPort)),
		fail:   fail,
		conns:  map[*proxyConn]struct{}{},
		stop:   make(chan struct{}),
	}
	p.mu.Lock()
	if err := p.ensureLocked(port); err != nil {
		p.mu.Unlock()
		return nil, err
	}
	p.mu.Unlock()
	go p.watch()
	return p, nil
}

func (p *adbProxy) ensureLocked(port int) error {
	if p.ln != nil {
		return nil
	}
	ln, err := net.Listen("tcp", net.JoinHostPort("127.0.0.1", strconv.Itoa(port)))
	if err != nil {
		return err
	}
	p.ln = ln
	p.port = ln.Addr().(*net.TCPAddr).Port
	go p.accept(ln)
	return nil
}

func (p *adbProxy) accept(ln net.Listener) {
	for {
		client, err := ln.Accept()
		if err != nil {
			return
		}
		go p.handle(client)
	}
}

func (p *adbProxy) handle(client net.Conn) {
	upstream, err := net.DialTimeout("tcp", p.target, 2*time.Second)
	if err != nil {
		_ = client.Close()
		return
	}
	pc := &proxyConn{client: client, upstream: upstream}
	p.mu.Lock()
	if p.failFileExists() {
		p.mu.Unlock()
		_ = client.Close()
		_ = upstream.Close()
		return
	}
	p.conns[pc] = struct{}{}
	p.mu.Unlock()
	defer func() {
		p.mu.Lock()
		delete(p.conns, pc)
		p.mu.Unlock()
		_ = client.Close()
		_ = upstream.Close()
	}()
	go func() { _, _ = io.Copy(upstream, client) }()
	_, _ = io.Copy(client, upstream)
}

func (p *adbProxy) failFileExists() bool {
	if p.fail == "" {
		return false
	}
	_, err := os.Stat(p.fail)
	return err == nil
}

func (p *adbProxy) watch() {
	ticker := time.NewTicker(100 * time.Millisecond)
	defer ticker.Stop()
	for {
		select {
		case <-p.stop:
			return
		case <-ticker.C:
			p.mu.Lock()
			if p.failFileExists() {
				if p.ln != nil {
					_ = p.ln.Close()
					p.ln = nil
				}
				for pc := range p.conns {
					_ = pc.client.Close()
					_ = pc.upstream.Close()
					delete(p.conns, pc)
				}
			} else {
				_ = p.ensureLocked(p.port)
			}
			p.mu.Unlock()
		}
	}
}

func (p *adbProxy) Close() {
	close(p.stop)
	p.mu.Lock()
	defer p.mu.Unlock()
	if p.ln != nil {
		_ = p.ln.Close()
		p.ln = nil
	}
	for pc := range p.conns {
		_ = pc.client.Close()
		_ = pc.upstream.Close()
		delete(p.conns, pc)
	}
}

// TestRealE2EAgent is a manual end-to-end harness entrypoint. It is skipped
// unless TTS_REAL_E2E=1, and uses an explicit private state directory so it
// never touches the installed TTS device agent service or its named pipe.
func TestRealE2EAgent(t *testing.T) {
	if os.Getenv("TTS_REAL_E2E") != "1" {
		t.Skip("real e2e agent harness disabled")
	}
	dir := os.Getenv("TTS_E2E_DIR")
	base := os.Getenv("TTS_E2E_BASE")
	code := os.Getenv("TTS_E2E_CODE")
	ca := os.Getenv("TTS_E2E_CA")
	stop := os.Getenv("TTS_E2E_STOP")
	if dir == "" || base == "" || stop == "" {
		t.Fatal("TTS_E2E_DIR, TTS_E2E_BASE and TTS_E2E_STOP are required")
	}
	if ca != "" {
		_ = os.Setenv("SSL_CERT_FILE", ca)
		_ = os.Setenv("GODEBUG", "x509sslcertoverrideplatform=1")
	}
	if err := os.MkdirAll(dir, 0o700); err != nil {
		t.Fatal(err)
	}
	// The test binary lives in a temporary directory with assets next to it;
	// credential files use the OS credential store under the explicit dir.
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	stopSeen := make(chan struct{})
	go func() {
		for {
			if _, err := os.Stat(stop); err == nil {
				cancel()
				close(stopSeen)
				return
			}
			select {
			case <-ctx.Done():
				return
			case <-time.After(200 * time.Millisecond):
			}
		}
	}()

	client := HTTPClient()
	manager := enroll.New(dir, client)
	err := manager.Resume(ctx)
	if errors.Is(err, enroll.ErrUnpaired) || errors.Is(err, os.ErrNotExist) {
		if code == "" {
			t.Fatalf("agent needs pairing code: %v", err)
		}
		manager = enroll.New(dir, client)
		if err = manager.Pair(ctx, base, code); err != nil {
			t.Fatalf("enroll pair: %v", err)
		}
	} else if err != nil {
		t.Fatalf("resume identity: %v", err)
	}
	if manager.Epoch == 0 {
		if err = manager.Boot(ctx); err != nil {
			t.Fatalf("boot: %v", err)
		}
	}
	fmt.Printf("E2E_AGENT_ENROLLED agent=%s epoch=%d base=%s\n", manager.AgentID(), manager.Epoch, manager.Base())

	adbPort := 5037
	if raw := os.Getenv("TTS_E2E_ADB_PROXY_PORT"); raw != "" {
		port := 0
		var err error
		if raw != "auto" {
			port, err = strconv.Atoi(raw)
			if err != nil || port <= 0 || port > 65535 {
				t.Fatalf("invalid TTS_E2E_ADB_PROXY_PORT %q", raw)
			}
		}
		target := 5037
		if rawTarget := os.Getenv("TTS_E2E_ADB_TARGET_PORT"); rawTarget != "" {
			if target, err = strconv.Atoi(rawTarget); err != nil {
				t.Fatalf("invalid TTS_E2E_ADB_TARGET_PORT %q", rawTarget)
			}
		}
		proxy, err := startADBProxy(port, target, os.Getenv("TTS_E2E_ADB_OFFLINE"))
		if err != nil {
			t.Fatalf("start adb proxy: %v", err)
		}
		defer proxy.Close()
		adbPort = proxy.port
		fmt.Printf("E2E_ADB_PROXY_READY port=%d target=%d\n", adbPort, target)
	}
	ctrl := &Controller{
		Dir:      dir,
		State:    "starting",
		Wake:     make(chan struct{}, 1),
		Presence: 30,
		Poll:     60,
		Local:    Local{Port: adbPort, LogDays: 7},
	}
	statusFile := filepath.Join(dir, "e2e-status.json")
	writeStatus := func() {
		ctrl.mu.Lock()
		seen := make([]map[string]string, 0, len(ctrl.Seen))
		for _, d := range ctrl.Seen {
			seen = append(seen, map[string]string{"serial": d.Serial, "state": d.State})
		}
		status := map[string]any{
			"state":        ctrl.State,
			"channel":      ctrl.ChannelID != "",
			"policy":       ctrl.Policy,
			"verified":     ctrl.Verified,
			"seen":         seen,
			"applied":      ctrl.Applied,
			"target":       ctrl.Target,
			"lastError":    ctrl.LastError,
			"syncError":    ctrl.SyncError,
			"activeSerial": ctrl.Serial,
			"session":      ctrl.SID != "",
			"at":           time.Now().UTC().Format(time.RFC3339Nano),
		}
		ctrl.mu.Unlock()
		if data, err := json.Marshal(status); err == nil {
			tmp := statusFile + ".tmp"
			if os.WriteFile(tmp, data, 0o600) == nil {
				_ = os.Rename(tmp, statusFile)
			}
		}
	}
	var seq int64
	done := make(chan error, 1)
	go func() { done <- runConnected(ctx, dir, manager, &seq, ctrl) }()
	ticker := time.NewTicker(500 * time.Millisecond)
	defer ticker.Stop()
	for {
		select {
		case err = <-done:
			writeStatus()
			if err != nil && !errors.Is(err, context.Canceled) {
				t.Fatalf("runConnected: %v", err)
			}
			fmt.Println("E2E_AGENT_STOPPED")
			return
		case <-ticker.C:
			writeStatus()
			select {
			case <-stopSeen:
			default:
			}
		}
	}
}
