package credential

import (
	"errors"
	"os"
	"path/filepath"
	"testing"
)

func TestMode(t *testing.T) {
	d := t.TempDir()
	if err := os.Chmod(d, 0700); err != nil {
		t.Fatal(err)
	}
	if err := Save(d, "test.dat", "TEST_key"); err != nil {
		t.Fatal(err)
	}
	p := filepath.Join(d, "test.dat")
	if info, err := os.Stat(p); err != nil || info.Mode().Perm() != 0600 {
		t.Fatal("mode")
	}
	if err := os.Chmod(p, 0644); err != nil {
		t.Fatal(err)
	}
	var s string
	if !errors.Is(Load(d, "test.dat", &s), ErrAccess) {
		t.Fatal("world readable")
	}
}
