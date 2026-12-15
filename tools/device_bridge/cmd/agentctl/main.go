package main

import (
	"bufio"
	"context"
	"encoding/json"
	"fmt"
	"github.com/brakchen/tts-erp/tools/device_bridge/internal/enroll"
	"github.com/brakchen/tts-erp/tools/device_bridge/internal/localapi"
	"os"
	"strings"
	"time"
)

func execute() error {
	if len(os.Args) != 2 {
		return fmt.Errorf("usage: agentctl status|devices|config.show|config.sync|pause|resume|device.set|settings.set|enroll.shops|enroll|disconnect|logs|diagnose")
	}
	op := os.Args[1]
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	req := localapi.Request{ID: enroll.ID(), Op: op}
	switch op {
	case "pause", "resume", "device.set", "settings.set", "enroll":
		raw, err := localapi.Call(ctx, localapi.Request{ID: enroll.ID(), Op: "status"})
		if err != nil {
			return err
		}
		var state struct {
			Data struct {
				Version *int64 `json:"localVersion"`
			}
		}
		if json.Unmarshal(raw, &state) != nil || state.Data.Version == nil {
			return fmt.Errorf("RECHECK_STATUS")
		}
		req.Version = state.Data.Version
	}
	switch op {
	case "device.set", "settings.set", "disconnect", "enroll.shops", "enroll":
		reader := bufio.NewReaderSize(os.Stdin, localapi.Limit)
		line, _, err := reader.ReadLine()
		if err != nil || len(line) >= localapi.Limit || !json.Valid(line) {
			return fmt.Errorf("expected one JSON object on stdin")
		}
		req.Args = line
	}
	data, err := localapi.Call(ctx, req)
	if err != nil {
		return err
	}
	fmt.Println(strings.TrimSpace(string(data)))
	var result struct{ Error json.RawMessage }
	if json.Unmarshal(data, &result) != nil || result.Error != nil {
		return fmt.Errorf("operation rejected")
	}
	return nil
}
func main() {
	if err := execute(); err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
}
