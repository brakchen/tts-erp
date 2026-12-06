package main

import (
	"bufio"
	"bytes"
	"fmt"
	"os"
	"path/filepath"
	"strings"
)

// applyEnv sets KEY=VALUE pairs from .env-style bytes without overriding values
// already present in the process environment.
func applyEnv(data []byte) error {
	scanner := bufio.NewScanner(bytes.NewReader(data))
	for scanner.Scan() {
		line := strings.TrimSpace(scanner.Text())
		if line == "" || strings.HasPrefix(line, "#") {
			continue
		}
		name, value, ok := strings.Cut(line, "=")
		if !ok {
			continue
		}
		name = strings.TrimSpace(name)
		if name == "" {
			continue
		}
		value = strings.Trim(strings.TrimSpace(value), `"'`)
		if _, exists := os.LookupEnv(name); exists {
			continue
		}
		if err := os.Setenv(name, value); err != nil {
			return err
		}
	}
	if err := scanner.Err(); err != nil {
		return fmt.Errorf("read env: %w", err)
	}
	return nil
}

func envFilePaths() []string {
	return []string{".env", filepath.Join(exeDir(), ".env")}
}

func sealedFilePaths() []string {
	return []string{".env.enc", filepath.Join(exeDir(), ".env.enc")}
}
