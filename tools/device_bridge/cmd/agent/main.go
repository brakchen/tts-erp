package main

import (
	"context"
	"github.com/brakchen/tts-erp/tools/device_bridge/internal/agent"
	"log/slog"
	"os"
	"os/signal"
	"syscall"
)

func main() {
	ctx, cancel := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer cancel()
	if err := agent.Run(ctx, agent.StateDir(), func(ctx context.Context) error { return agent.Serve(ctx, agent.StateDir()) }); err != nil {
		slog.Error("agent startup or execution failed", "type", "service")
		os.Exit(1)
	}
}
