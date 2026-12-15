package credential

import (
	"github.com/billgraziano/dpapi"
	"os"
)

func check(dir, path string) error {
	for _, p := range []string{dir, path} {
		info, err := os.Lstat(p)
		if p == path && os.IsNotExist(err) {
			continue
		}
		if err != nil || info.Mode()&os.ModeSymlink != 0 || (p == dir && !info.IsDir()) || (p == path && !info.Mode().IsRegular()) {
			return ErrAccess
		}
	}
	return nil
}
func seal(b []byte) ([]byte, error) { return dpapi.EncryptBytes(b) }
func open(b []byte) ([]byte, error) { return dpapi.DecryptBytes(b) }
func syncDir(string) error          { return nil }
