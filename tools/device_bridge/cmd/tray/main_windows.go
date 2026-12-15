package main

import (
	"github.com/brakchen/tts-erp/tools/device_bridge/internal/tray"
	"os"
)

func main() {
	if err := tray.Run(); err != nil {
		os.Exit(1)
	}
}
