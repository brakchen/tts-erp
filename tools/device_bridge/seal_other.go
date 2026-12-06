//go:build !windows

package main

import "fmt"

func loadSealedEnv() error { return nil }

func sealEnv() error { return fmt.Errorf("DPAPI sealing is only available on Windows") }
