package updates

import (
	"encoding/json"
	"os"
	"path/filepath"
)

type Journal struct {
	Previous, Target, ID, Result, AgentID string
	Sequence, LocalVersion                int64
	Paused                                bool
}

func Read(root string) (j Journal, err error) {
	b, err := os.ReadFile(filepath.Join(root, "update.json"))
	if err != nil {
		return j, err
	}
	err = json.Unmarshal(b, &j)
	return
}
func (j Journal) Save(root string) error {
	path := filepath.Join(root, "update.json")
	b, _ := json.Marshal(j)
	f, err := os.OpenFile(path+".tmp", os.O_CREATE|os.O_WRONLY|os.O_TRUNC, 0644)
	if err != nil {
		return err
	}
	_, err = f.Write(b)
	if err == nil {
		err = f.Sync()
	}
	f.Close()
	if err != nil {
		return err
	}
	return os.Rename(path+".tmp", path)
}
func Installed() Journal {
	exe, _ := os.Executable()
	j, _ := Read(filepath.Dir(filepath.Dir(filepath.Dir(exe))))
	return j
}
