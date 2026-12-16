package main

import (
	"fmt"
	"golang.org/x/sys/windows"
	"os"
	"path/filepath"
	"strings"
)

// Keep the privileged task in Program Files even when the service lives on a
// custom drive. Pin the installed directory's NTFS identity at bootstrap and
// hold each path component without FILE_SHARE_DELETE until the task exits.
func holdRoot(root string, bind bool) (func(), bool) {
	handles := []windows.Handle{}
	release := func() {
		for _, h := range handles {
			windows.CloseHandle(h)
		}
	}
	reject := func() (func(), bool) { release(); return nil, false }
	drive := filepath.VolumeName(root)
	if len(drive) != 2 || !filepath.IsAbs(root) || filepath.Clean(root) != root || !strings.EqualFold(filepath.Base(root), name) {
		return reject()
	}
	path := drive + "\\"
	var info windows.ByHandleFileInformation
	for _, part := range strings.Split(root[len(path):], "\\") {
		path = filepath.Join(path, part)
		h, e := windows.CreateFile(windows.StringToUTF16Ptr(path), windows.FILE_READ_ATTRIBUTES|windows.READ_CONTROL, windows.FILE_SHARE_READ|windows.FILE_SHARE_WRITE, nil, windows.OPEN_EXISTING, windows.FILE_FLAG_BACKUP_SEMANTICS|windows.FILE_FLAG_OPEN_REPARSE_POINT, 0)
		if e != nil {
			return reject()
		}
		handles = append(handles, h)
		if windows.GetFileInformationByHandle(h, &info) != nil || info.FileAttributes&windows.FILE_ATTRIBUTE_REPARSE_POINT != 0 || info.FileAttributes&windows.FILE_ATTRIBUTE_DIRECTORY == 0 {
			return reject()
		}
	}
	sd, e := windows.GetSecurityInfo(handles[len(handles)-1], windows.SE_FILE_OBJECT, windows.OWNER_SECURITY_INFORMATION|windows.DACL_SECURITY_INFORMATION)
	if e != nil {
		return reject()
	}
	owner, _, e := sd.Owner()
	if e != nil || !(owner.IsWellKnown(windows.WinLocalSystemSid) || owner.IsWellKnown(windows.WinBuiltinAdministratorsSid)) {
		return reject()
	}
	control, _, e := sd.Control()
	if e != nil || control&windows.SE_DACL_PROTECTED == 0 {
		return reject()
	}
	id := fmt.Sprintf("%x:%x:%x", info.VolumeSerialNumber, info.FileIndexHigh, info.FileIndexLow)
	exe, e := os.Executable()
	if e != nil {
		return reject()
	}
	file := filepath.Join(filepath.Dir(exe), "installation.id")
	if bind {
		if os.WriteFile(file, []byte(id), 0600) != nil {
			return reject()
		}
	} else if actual, e := os.ReadFile(file); e != nil || string(actual) != id {
		return reject()
	}
	return release, true
}
