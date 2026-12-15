package localapi

import (
	"context"
	"errors"
	"github.com/Microsoft/go-winio"
	"golang.org/x/sys/windows"
	"net"
	"runtime"
)

const endpoint = `\\.\pipe\TtsDeviceAgent.v1`

// github.com/Microsoft/go-winio v0.6.2 (MIT) rejects remote pipe clients.
func Listen() (net.Listener, error) {
	acl := "D:P(A;;GA;;;SY)(A;;GA;;;BA)"
	self, e := windows.GetCurrentProcessToken().GetTokenUser()
	if e != nil {
		return nil, e
	}
	acl += "(A;;GA;;;" + self.User.Sid.String() + ")"
	if sid, _, _, e := windows.LookupSID("", `TtsDeviceAgentUsers`); e == nil {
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
