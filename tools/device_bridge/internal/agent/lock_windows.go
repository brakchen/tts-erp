package agent

import (
	"errors"
	"golang.org/x/sys/windows"
	"os"
	"path/filepath"
)

func lock(f *os.File) error {
	err := windows.LockFileEx(windows.Handle(f.Fd()), windows.LOCKFILE_EXCLUSIVE_LOCK|windows.LOCKFILE_FAIL_IMMEDIATELY, 0, 1, 0, &windows.Overlapped{})
	if errors.Is(err, windows.ERROR_LOCK_VIOLATION) {
		return ErrRunning
	}
	return err
}
func StateDir() string {
	base := os.Getenv("ProgramData")
	if !filepath.IsAbs(base) {
		base = "C:\\ProgramData"
	}
	return filepath.Join(base, "TtsDeviceAgent")
}
