package credential

import (
	"os"
	"syscall"
)

func check(dir, path string) error {
	for _, p := range []string{dir, path} {
		info, err := os.Lstat(p)
		if p == path && os.IsNotExist(err) {
			continue
		}
		if err != nil || info.Mode().Perm()&0077 != 0 || info.Sys().(*syscall.Stat_t).Uid != uint32(os.Geteuid()) || (p == dir && !info.IsDir()) || (p == path && !info.Mode().IsRegular()) {
			return ErrAccess
		}
	}
	return nil
}
func seal(b []byte) ([]byte, error) { return b, nil }
func open(b []byte) ([]byte, error) { return b, nil }
func syncDir(dir string) error {
	d, err := os.Open(dir)
	if err != nil {
		return ErrAccess
	}
	defer d.Close()
	if d.Sync() != nil {
		return ErrAccess
	}
	return nil
}
