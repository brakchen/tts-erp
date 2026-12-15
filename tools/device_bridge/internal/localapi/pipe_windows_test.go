package localapi

import (
	"context"
	"fmt"
	"github.com/Microsoft/go-winio"
	"golang.org/x/sys/windows"
	"net"
	"os"
	"testing"
	"time"
)

func TestPipeIdentity(t *testing.T) {
	name := fmt.Sprintf(`\\.\pipe\TEST_astra_%d`, os.Getpid())
	sid, e := windows.GetCurrentProcessToken().GetTokenUser()
	if e != nil {
		t.Fatal(e)
	}
	l, e := winio.ListenPipe(name, &winio.PipeConfig{SecurityDescriptor: "D:P(A;;GA;;;" + sid.User.Sid.String() + ")"})
	if e != nil {
		t.Fatal(e)
	}
	defer l.Close()
	done := make(chan error, 1)
	go func() {
		var c net.Conn
		c, err := l.Accept()
		if err == nil {
			defer c.Close()
			buf := make([]byte, 1)
			_, err = c.Read(buf)
			if err == nil {
				_, err = Peer(c)
			}
		}
		done <- err
	}()
	ctx, cancel := context.WithTimeout(t.Context(), 3*time.Second)
	defer cancel()
	c, e := winio.DialPipeAccessImpLevel(ctx, name, windows.FILE_READ_DATA|windows.FILE_WRITE_DATA|windows.SYNCHRONIZE, winio.PipeImpLevelIdentification)
	if e != nil {
		t.Fatal(e)
	}
	defer c.Close()
	c.Write([]byte{1})
	select {
	case e := <-done:
		if e != nil {
			t.Fatal(e)
		}
	case <-ctx.Done():
		t.Fatal("timeout")
	}
}
func TestOperatorSnapshot(t *testing.T) {
	if len(directOperators("TtsDeviceAgentMissingGroup_TEST")) != 0 {
		t.Fatal("unknown group")
	}
	for _, sid := range directOperators("TtsDeviceAgentUsers") {
		if _, err := windows.StringToSid(sid); err != nil {
			t.Fatal(err)
		}
	}
}
