package main

import (
	"crypto/sha256"
	"encoding/hex"
	"fmt"
	"github.com/brakchen/tts-erp/tools/device_bridge/internal/control"
	"io"
	"net/http"
	"os"
	"path/filepath"
	"time"
)

const scrcpyServerSHA256 = control.SHA256

var scrcpyServerURL = "https://github.com/Genymobile/scrcpy/releases/download/v" +
	scrcpyServerVersion + "/scrcpy-server-v" + scrcpyServerVersion

// fetchScrcpyServer downloads the pinned scrcpy-server binary and verifies its
// SHA-256 before replacing the target file. It mirrors
// scripts/fetch-scrcpy-server.mjs from the previous Node implementation.
func fetchScrcpyServer(target string) error {
	if data, err := os.ReadFile(target); err == nil {
		if digest(data) == scrcpyServerSHA256 {
			fmt.Printf("already present: %s (%d bytes)\n", target, len(data))
			return nil
		}
	}

	client := &http.Client{Timeout: 5 * time.Minute}
	response, err := client.Get(scrcpyServerURL)
	if err != nil {
		return err
	}
	defer response.Body.Close()
	if response.StatusCode != http.StatusOK {
		return fmt.Errorf("download failed: HTTP %d %s", response.StatusCode, scrcpyServerURL)
	}

	data, err := io.ReadAll(response.Body)
	if err != nil {
		return err
	}
	if got := digest(data); got != scrcpyServerSHA256 {
		return fmt.Errorf("checksum mismatch: expected %s, got %s", scrcpyServerSHA256, got)
	}
	if err := os.MkdirAll(filepath.Dir(target), 0o755); err != nil {
		return err
	}

	temp := target + ".tmp"
	if err := os.WriteFile(temp, data, 0o644); err != nil {
		return err
	}
	if err := os.Rename(temp, target); err != nil {
		_ = os.Remove(temp)
		return err
	}
	fmt.Printf("wrote %s (%d bytes)\n", target, len(data))
	return nil
}

func digest(data []byte) string {
	sum := sha256.Sum256(data)
	return hex.EncodeToString(sum[:])
}
