package agent

import (
	"context"
	"crypto/sha256"
	"fmt"
	"net"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"time"
)

// Leave an existing shared server alone. Only a verified installed package
// may bootstrap its own server on a vacant default loopback port.
func startPackagedADB(parent context.Context, port int) {
	if port != 0 && port != 5037 {
		return
	}
	exe, err := os.Executable()
	if err != nil {
		return
	}
	dir := filepath.Dir(exe)
	if _, err = os.Stat(filepath.Join(dir, "SHA256SUMS")); err != nil {
		return
	}
	name, digest := "adb", "7c8042370cb04ad0f6ead179174d8cc52f119ffbcafdefe6db9a4db49b731f95"
	if runtime.GOOS == "windows" {
		name, digest = "adb.exe", "bae5ce98846b19caa74a34900850caa8b21d01976932b2ad83baeb5de5651aee"
	}
	binary := filepath.Join(dir, "platform-tools", name)
	b, err := os.ReadFile(binary)
	if err != nil || fmt.Sprintf("%x", sha256.Sum256(b)) != digest {
		return
	}
	conn, err := net.DialTimeout("tcp", "127.0.0.1:5037", time.Second)
	if err == nil {
		conn.Close()
		return
	}
	ctx, cancel := context.WithTimeout(parent, 8*time.Second)
	defer cancel()
	cmd := exec.CommandContext(ctx, binary, "-L", "tcp:127.0.0.1:5037", "start-server")
	cmd.Dir = filepath.Dir(binary)
	_ = cmd.Run()
}
