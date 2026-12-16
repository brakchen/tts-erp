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

type Activate func(dir string, j Journal) bool

// The unfinished journal is deliberately left durable until the service,
// login entry and rollback pointer all agree.
func (j Journal) Switch(root string, activate Activate) {
	if j.Save(root) != nil {
		return
	}
	if !activate(j.Target, j) || os.WriteFile(filepath.Join(root, "previous.txt"), []byte(j.Previous), 0644) != nil {
		j.Recover(root, activate)
		return
	}
	j.Result = "已更新"
	j.Save(root)
}

func (j Journal) Recover(root string, activate Activate) {
	if filepath.Dir(j.Previous) != filepath.Join(root, "versions") {
		return
	}
	j.Result = "恢复失败"
	if activate(j.Previous, j) {
		j.Result = "已回退"
	}
	j.Save(root)
}
