package main

import (
	"os"
	"testing"
)

func TestApplyEnvKeepsExistingValues(t *testing.T) {
	t.Setenv("TEST_APPLY_PRESENT", "keep")
	if err := os.Unsetenv("TEST_APPLY_NEW"); err != nil {
		t.Fatalf("unset: %v", err)
	}
	t.Cleanup(func() { _ = os.Unsetenv("TEST_APPLY_NEW") })

	err := applyEnv([]byte("# comment\nTEST_APPLY_PRESENT=replace\nTEST_APPLY_NEW=\"quoted\"\n\n"))
	if err != nil {
		t.Fatalf("applyEnv: %v", err)
	}
	if got := os.Getenv("TEST_APPLY_PRESENT"); got != "keep" {
		t.Fatalf("existing value = %q", got)
	}
	if got := os.Getenv("TEST_APPLY_NEW"); got != "quoted" {
		t.Fatalf("new value = %q", got)
	}
}
