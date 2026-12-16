package main

import (
	"context"
	"fmt"
	"github.com/brakchen/tts-erp/tools/device_bridge/internal/agent"
	"github.com/brakchen/tts-erp/tools/device_bridge/internal/enroll"
	"github.com/brakchen/tts-erp/tools/device_bridge/internal/service"
	"log/slog"
	"os"
	"os/signal"
	"syscall"
)

func run(ctx context.Context) error {
	dir := agent.StateDir()
	return agent.Run(ctx, dir, func(ctx context.Context) error { return agent.Serve(ctx, dir) })
}
func main() {
	if len(os.Args) == 2 && os.Args[1] == "--version" {
		fmt.Println(enroll.Version)
		return
	}
	handled, err := service.Dispatch(run)
	if err != nil {
		os.Exit(1)
	}
	if handled {
		return
	}
	ctx, cancel := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer cancel()
	if err := run(ctx); err != nil {
		slog.Error("agent startup or execution failed", "type", "service")
		os.Exit(1)
	}
}
