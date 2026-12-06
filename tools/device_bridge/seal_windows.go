//go:build windows

package main

import (
	"fmt"
	"os"
	"path/filepath"

	"github.com/billgraziano/dpapi"
)

// loadSealedEnv decrypts .env.enc with the current Windows user's DPAPI key.
// A present but undecryptable file is fatal: silently falling back to another
// config would hide a moved/corrupted credential file.
func loadSealedEnv() error {
	for _, path := range sealedFilePaths() {
		data, err := os.ReadFile(path)
		if err != nil {
			continue
		}
		plain, err := dpapi.DecryptBytes(data)
		if err != nil {
			return fmt.Errorf("decrypt %s: %w", path, err)
		}
		return applyEnv(plain)
	}
	return nil
}

func sealEnv() error {
	for _, path := range envFilePaths() {
		data, err := os.ReadFile(path)
		if err != nil {
			continue
		}
		encrypted, err := dpapi.EncryptBytes(data)
		if err != nil {
			return fmt.Errorf("encrypt %s: %w", path, err)
		}
		target := filepath.Join(filepath.Dir(path), ".env.enc")
		if err := os.WriteFile(target, encrypted, 0o600); err != nil {
			return err
		}
		fmt.Printf("sealed %s -> %s (DPAPI, current user)\n", path, target)
		fmt.Println("plaintext .env is still present; remove it after verifying the bridge starts")
		return nil
	}
	return fmt.Errorf("no .env found in the working directory or next to the executable")
}
