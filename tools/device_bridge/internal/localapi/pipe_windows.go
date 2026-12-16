package localapi

import (
	"context"
	"errors"
	"github.com/Microsoft/go-winio"
	"golang.org/x/sys/windows"
	"net"
	"runtime"
	"unsafe"
)

const endpoint = `\\.\pipe\TtsDeviceAgent.v1`

// A newly authorized desktop still has its old logon token. Include only
// direct user members of the local operator group at service startup.
// Group ACLs and the independent administrator check remain in force.
func directOperators(group string) []string {
	name, err := windows.UTF16PtrFromString(group)
	if err != nil {
		return nil
	}
	type member struct {
		sid  *windows.SID
		use  uint32
		name *uint16
	}
	var buf *byte
	var count, total uint32
	proc := windows.NewLazySystemDLL("netapi32.dll").NewProc("NetLocalGroupGetMembers")
	result, _, _ := proc.Call(0, uintptr(unsafe.Pointer(name)), 1, uintptr(unsafe.Pointer(&buf)), 0xffffffff, uintptr(unsafe.Pointer(&count)), uintptr(unsafe.Pointer(&total)), 0)
	if buf == nil {
		return nil
	}
	defer windows.NetApiBufferFree(buf)
	if result != 0 || count > 256 {
		return nil
	}
	var users []string
	for _, m := range unsafe.Slice((*member)(unsafe.Pointer(buf)), count) {
		if m.use == windows.SidTypeUser && m.sid != nil && m.sid.IsValid() {
			users = append(users, m.sid.String())
		}
	}
	return users
}

// github.com/Microsoft/go-winio v0.6.2 (MIT) rejects remote pipe clients.
func Listen() (net.Listener, error) {
	acl := "D:P(A;;GA;;;SY)(A;;GA;;;BA)"
	self, e := windows.GetCurrentProcessToken().GetTokenUser()
	if e != nil {
		return nil, e
	}
	acl += "(A;;GA;;;" + self.User.Sid.String() + ")"
	computer, err := windows.ComputerName()
	if err != nil {
		return nil, err
	}
	if sid, _, _, e := windows.LookupSID("", computer+`\TtsDeviceAgentUsers`); e == nil {
		for _, user := range directOperators("TtsDeviceAgentUsers") {
			acl += "(A;;0x12019b;;;" + user + ")"
		}
		acl += "(A;;0x12019b;;;" + sid.String() + ")"
	}
	return winio.ListenPipe(endpoint, &winio.PipeConfig{SecurityDescriptor: acl})
}

var impersonate = windows.NewLazySystemDLL("advapi32.dll").NewProc("ImpersonateNamedPipeClient")

func Peer(c net.Conn) (bool, error) {
	pipe, ok := c.(interface{ Fd() uintptr })
	if !ok {
		return false, errors.New("FORBIDDEN")
	}
	sid, e := windows.CreateWellKnownSid(windows.WinBuiltinAdministratorsSid)
	if e != nil {
		return false, e
	}
	runtime.LockOSThread()
	okCall, _, err := impersonate.Call(pipe.Fd())
	if okCall == 0 {
		runtime.UnlockOSThread()
		return false, err
	}
	member, e := windows.Token(0).IsMember(sid)
	if windows.RevertToSelf() != nil {
		panic("revert impersonation failed")
	}
	runtime.UnlockOSThread()
	return member, e
}
func dial(ctx context.Context) (net.Conn, error) {
	return winio.DialPipeAccessImpLevel(ctx, endpoint, windows.FILE_READ_DATA|windows.FILE_WRITE_DATA|windows.SYNCHRONIZE, winio.PipeImpLevelIdentification)
}
