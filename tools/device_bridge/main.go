// Command bridge is the tts-erp device bridge: an authenticated WebSocket
// relay to the local ADB Server. The browser side is Tango (@yume-chan/adb);
// this process only forwards raw ADB Server bytes and never parses ADB or
// scrcpy packets. The relay shape follows tango-adb/bridge-rs (MIT).
package main

import (
	"context"
	"errors"
	"flag"
	"fmt"
	"net"
	"net/http"
	"os"
	"os/signal"
	"strconv"
	"syscall"
	"time"
)

func main() {
	console := flag.Bool("console", false, "also write logs to stdout/stderr")
	fetch := flag.Bool("fetch-server", false, "download and verify the pinned scrcpy-server asset")
	seal := flag.Bool("seal", false, "encrypt .env into .env.enc with Windows DPAPI")
	flag.Parse()

	if *seal {
		if err := sealEnv(); err != nil {
			fmt.Fprintln(os.Stderr, "seal:", err)
			os.Exit(1)
		}
		return
	}

	if *fetch {
		target := defaultScrcpyPath()
		if err := fetchScrcpyServer(target); err != nil {
			fmt.Fprintln(os.Stderr, "fetch-server:", err)
			os.Exit(1)
		}
		return
	}

	if err := loadSealedEnv(); err != nil {
		fmt.Fprintln(os.Stderr, "config:", err)
		os.Exit(2)
	}

	cfg, err := loadConfig()
	if err != nil {
		fmt.Fprintln(os.Stderr, "config:", err)
		os.Exit(2)
	}

	logger, closer, err := newLogger(cfg.LogPath, *console)
	if err != nil {
		fmt.Fprintln(os.Stderr, "log:", err)
		os.Exit(2)
	}
	defer closer.Close()

	addr := net.JoinHostPort(cfg.Host, strconv.Itoa(cfg.Port))
	httpServer := &http.Server{
		Addr:              addr,
		Handler:           newServer(cfg, logger),
		ReadHeaderTimeout: 10 * time.Second,
	}

	go func() {
		stop := make(chan os.Signal, 1)
		signal.Notify(stop, os.Interrupt, syscall.SIGTERM)
		<-stop
		ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
		defer cancel()
		_ = httpServer.Shutdown(ctx)
	}()

	// Bind before logging so a port conflict is reported as a bind error and
	// never as a successful listen.
	listener, err := net.Listen("tcp", addr)
	if err != nil {
		logger.Fatalf("listen: %v", err)
	}
	logger.Printf("device bridge listening on http://%s", listener.Addr())
	logger.Printf("ADB server target %s", net.JoinHostPort(cfg.ADBHost, strconv.Itoa(cfg.ADBPort)))
	ensureADBServer(cfg, logger)
	startPresenceReporter(cfg, logger)
	if err := httpServer.Serve(listener); err != nil && !errors.Is(err, http.ErrServerClosed) {
		logger.Fatalf("serve: %v", err)
	}
	logger.Printf("device bridge stopped")
}
