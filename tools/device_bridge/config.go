package main

import (
	"fmt"
	"github.com/brakchen/tts-erp/tools/device_bridge/internal/control"
	"io"
	"log"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"time"

	"github.com/joho/godotenv"
)

const (
	scrcpyServerVersion = control.Version
	defaultListenHost   = "127.0.0.1"
	defaultListenPort   = 15038
	defaultADBHost      = "127.0.0.1"
	defaultADBPort      = 5037
	defaultPresenceSecs = 30
	minSecretLength     = 32
)

const defaultAllowedOrigins = "https://chen.daqiangplatform.com,http://localhost:5173,http://127.0.0.1:5173"

type config struct {
	Host           string
	Port           int
	Secret         string
	ADBHost        string
	ADBPort        int
	ScrcpyServer   string
	AllowedOrigins map[string]struct{}
	LogPath        string
	ErpURL         string
	ErpAPIKey      string
	PresencePeriod time.Duration
}

func exeDir() string {
	exe, err := os.Executable()
	if err != nil {
		return "."
	}
	return filepath.Dir(exe)
}

func defaultScrcpyPath() string {
	return filepath.Join(exeDir(), "assets", "scrcpy-server-v"+scrcpyServerVersion)
}

// loadConfig reads environment variables with the same names and defaults as
// the previous Node bridge. A .env file in the working directory (or next to
// the executable) is loaded without overriding variables already set.
func loadConfig() (config, error) {
	if err := godotenv.Load(); err != nil {
		_ = godotenv.Load(filepath.Join(exeDir(), ".env"))
	}

	port, err := envInt("DEVICE_BRIDGE_PORT", defaultListenPort)
	if err != nil {
		return config{}, err
	}
	adbPort, err := envInt("ADB_SERVER_PORT", defaultADBPort)
	if err != nil {
		return config{}, err
	}

	secret := os.Getenv("DEVICE_BRIDGE_SECRET")
	if len(secret) < minSecretLength {
		return config{}, fmt.Errorf("DEVICE_BRIDGE_SECRET must be at least %d characters", minSecretLength)
	}

	scrcpy := os.Getenv("DEVICE_BRIDGE_SCRCPY_SERVER")
	if scrcpy == "" {
		scrcpy = defaultScrcpyPath()
	}

	allowed := map[string]struct{}{}
	rawOrigins := os.Getenv("DEVICE_BRIDGE_ALLOWED_ORIGINS")
	if rawOrigins == "" {
		rawOrigins = defaultAllowedOrigins
	}
	for _, origin := range strings.Split(rawOrigins, ",") {
		if origin = strings.TrimSpace(origin); origin != "" {
			allowed[origin] = struct{}{}
		}
	}

	logPath := os.Getenv("DEVICE_BRIDGE_LOG")
	if logPath == "" {
		logPath = filepath.Join(exeDir(), "bridge.log")
	}

	presenceSecs, err := envInt("DEVICE_PRESENCE_INTERVAL_SECONDS", defaultPresenceSecs)
	if err != nil {
		return config{}, err
	}
	erpURL := strings.TrimRight(strings.TrimSpace(os.Getenv("TTS_ERP_API_URL")), "/")

	return config{
		Host:           envString("DEVICE_BRIDGE_HOST", defaultListenHost),
		Port:           port,
		Secret:         secret,
		ADBHost:        envString("ADB_SERVER_HOST", defaultADBHost),
		ADBPort:        adbPort,
		ScrcpyServer:   scrcpy,
		AllowedOrigins: allowed,
		LogPath:        logPath,
		ErpURL:         erpURL,
		ErpAPIKey:      strings.TrimSpace(os.Getenv("TTS_ERP_API_KEY")),
		PresencePeriod: time.Duration(presenceSecs) * time.Second,
	}, nil
}

func envString(name, fallback string) string {
	if value := os.Getenv(name); value != "" {
		return value
	}
	return fallback
}

func envInt(name string, fallback int) (int, error) {
	raw := os.Getenv(name)
	if raw == "" {
		return fallback, nil
	}
	value, err := strconv.Atoi(raw)
	if err != nil || value <= 0 || value > 65535 {
		return 0, fmt.Errorf("%s must be an integer between 1 and 65535", name)
	}
	return value, nil
}

// newLogger writes to a file so a windowsgui build (no console) still leaves
// diagnostics. One previous file is kept as <name>.1 once the log grows past
// 5 MiB.
func newLogger(path string, console bool) (*log.Logger, io.Closer, error) {
	if info, err := os.Stat(path); err == nil && info.Size() > 5<<20 {
		_ = os.Remove(path + ".1")
		_ = os.Rename(path, path+".1")
	}
	file, err := os.OpenFile(path, os.O_CREATE|os.O_APPEND|os.O_WRONLY, 0o644)
	if err != nil {
		return nil, nil, err
	}
	writer := io.Writer(file)
	if console {
		writer = io.MultiWriter(file, os.Stderr)
	}
	return log.New(writer, "", log.LstdFlags), file, nil
}
