package credential

import (
	"encoding/json"
	"errors"
	"os"
	"path/filepath"
)

var ErrAccess = errors.New("CREDENTIAL_ACCESS")
var ErrDecode = errors.New("CREDENTIAL_DECRYPT")

func Load(dir, name string, out any) error {
	path := filepath.Join(dir, name)
	if err := check(dir, path); err != nil {
		return err
	}
	b, err := os.ReadFile(path)
	if os.IsNotExist(err) {
		return os.ErrNotExist
	}
	if err != nil {
		return ErrAccess
	}
	plain, err := open(b)
	if err != nil || json.Unmarshal(plain, out) != nil {
		return ErrDecode
	}
	return nil
}
func Save(dir, name string, data any) error {
	path := filepath.Join(dir, name)
	if err := check(dir, path); err != nil {
		return err
	}
	plain, err := json.Marshal(data)
	if err != nil {
		return ErrDecode
	}
	b, err := seal(plain)
	if err != nil {
		return ErrDecode
	}
	f, err := os.CreateTemp(dir, ".agent-*")
	if err != nil {
		return ErrAccess
	}
	defer os.Remove(f.Name())
	if _, err = f.Write(b); err == nil {
		err = f.Sync()
	}
	closeErr := f.Close()
	if err != nil || closeErr != nil || os.Rename(f.Name(), path) != nil {
		return ErrAccess
	}
	return syncDir(dir)
}
