package localapi

import (
	"context"
	"errors"
	"golang.org/x/sys/unix"
	"net"
	"os"
)

const endpoint = "/run/tts-device-agent/control.sock"

func Listen() (net.Listener, error) {
	// The service manager owns RuntimeDirectory and the authorized group.
	if info, e := os.Lstat(endpoint); e == nil {
		if info.Mode()&os.ModeSocket == 0 {
			return nil, errors.New("INVALID_SOCKET")
		}
		if e = os.Remove(endpoint); e != nil {
			return nil, e
		}
	}
	l, e := net.Listen("unix", endpoint)
	if e != nil {
		return nil, e
	}
	if e = os.Chmod(endpoint, 0660); e != nil {
		l.Close()
		return nil, e
	}
	return l, nil
}
func Peer(c net.Conn) (bool, error) {
	uc, ok := c.(*net.UnixConn)
	if !ok {
		return false, errors.New("FORBIDDEN")
	}
	raw, e := uc.SyscallConn()
	if e != nil {
		return false, e
	}
	var who *unix.Ucred
	if e = raw.Control(func(fd uintptr) { who, _ = unix.GetsockoptUcred(int(fd), unix.SOL_SOCKET, unix.SO_PEERCRED) }); e != nil || who == nil {
		return false, errors.New("FORBIDDEN")
	}
	return who.Uid == 0, nil
}
func dial(ctx context.Context) (net.Conn, error) {
	return (&net.Dialer{}).DialContext(ctx, "unix", endpoint)
}
