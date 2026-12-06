package main

import (
	"log"
	"net"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"strings"
	"time"
)

const adbProbeTimeout = 300 * time.Millisecond

// bundledADBPath returns an adb binary shipped next to the bridge. The
// installer extracts the pinned platform-tools archive into platform-tools/.
func bundledADBPath() string {
	if value := strings.TrimSpace(os.Getenv("ADB_BINARY")); value != "" {
		return value
	}
	candidates := []string{
		filepath.Join(exeDir(), "platform-tools", "adb.exe"),
		filepath.Join(exeDir(), "platform-tools", "adb"),
		filepath.Join(exeDir(), "adb.exe"),
	}
	for _, candidate := range candidates {
		if info, err := os.Stat(candidate); err == nil && !info.IsDir() {
			return candidate
		}
	}
	return ""
}

func adbServerListening(host string, port int) bool {
	conn, err := net.DialTimeout("tcp", net.JoinHostPort(host, strconv.Itoa(port)), adbProbeTimeout)
	if err != nil {
		return false
	}
	_ = conn.Close()
	return true
}

// ensureADBServer starts the bundled adb server when nothing is listening yet.
// It is safe to call repeatedly: an existing server (including a user-installed
// platform-tools) is reused and never restarted.
func ensureADBServer(cfg config, logger *log.Logger) bool {
	if adbServerListening(cfg.ADBHost, cfg.ADBPort) {
		return true
	}
	adb := bundledADBPath()
	if adb == "" {
		logger.Printf("adb server not reachable and no bundled adb found (expected platform-tools/adb.exe)")
		return false
	}

	if cfg.ADBHost != "127.0.0.1" && cfg.ADBHost != "localhost" && cfg.ADBHost != "::1" {
		logger.Printf("adb server %s:%d is not local; refusing to start it", cfg.ADBHost, cfg.ADBPort)
		return false
	}
	args := []string{"start-server"}
	if cfg.ADBPort != 5037 {
		args = []string{"-P", strconv.Itoa(cfg.ADBPort), "start-server"}
	}
	command := exec.Command(adb, args...)
	command.Dir = filepath.Dir(adb)
	hideWindow(command)
	output, err := command.CombinedOutput()
	if err != nil {
		logger.Printf("adb start-server failed: %v %s", err, strings.TrimSpace(string(output)))
		return false
	}
	for attempt := 0; attempt < 20; attempt++ {
		if adbServerListening(cfg.ADBHost, cfg.ADBPort) {
			logger.Printf("started adb server from %s", adb)
			return true
		}
		time.Sleep(250 * time.Millisecond)
	}
	logger.Printf("adb start-server exited but %s:%d is still not listening",
		cfg.ADBHost, cfg.ADBPort)
	return false
}
