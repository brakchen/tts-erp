package localapi

import (
	"net"
	"os"
	"path/filepath"
	"testing"
)

func TestPeer(t *testing.T) {
	name := filepath.Join(t.TempDir(), "control.sock")
	l, e := net.Listen("unix", name)
	if e != nil {
		t.Fatal(e)
	}
	defer l.Close()
	c, e := net.Dial("unix", name)
	if e != nil {
		t.Fatal(e)
	}
	defer c.Close()
	server, e := l.Accept()
	if e != nil {
		t.Fatal(e)
	}
	defer server.Close()
	admin, e := Peer(server)
	if e != nil || admin != (os.Geteuid() == 0) {
		t.Fatal(e)
	}
}
