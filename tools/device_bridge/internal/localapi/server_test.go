package localapi

import (
	"context"
	"encoding/json"
	"io"
	"net"
	"strings"
	"testing"
	"time"
)

func TestBoundary(t *testing.T) {
	for _, c := range []struct {
		line  string
		admin bool
		want  string
	}{
		{`{"id":"TEST_1","op":"resume","expectedVersion":0}`, false, "FORBIDDEN"},
		{`{"id":"TEST_1","op":"resume","admin":true}`, false, "INVALID_REQUEST"},
		{`{"id":"TEST_1","op":"status"}`, false, "running"},
		{`{"id":"TEST_1","op":"logs"}`, false, "running"},
		{`{"id":"TEST_1","op":"diagnose"}`, false, "FORBIDDEN"},
		{`{"id":"TEST_1","op":"config.sync"}`, true, "running"},
		{strings.Repeat("A", 131073), true, "INVALID_REQUEST"},
	} {
		a, b := net.Pipe()
		go Handle(t.Context(), a, func(net.Conn) (bool, error) { return c.admin, nil }, func(context.Context, Request) (any, error) { return "running", nil })
		b.SetDeadline(time.Now().Add(2 * time.Second))
		go io.WriteString(b, c.line+"\n")
		var raw json.RawMessage
		if err := json.NewDecoder(b).Decode(&raw); err != nil || !strings.Contains(string(raw), c.want) {
			t.Fatal(err, string(raw))
		}
		b.Close()
	}
}
func TestRealCapabilities(t *testing.T) {
	for _, admin := range []bool{false, true} {
		a, b := net.Pipe()
		go Handle(t.Context(), a, func(net.Conn) (bool, error) { return admin, nil }, func(context.Context, Request) (any, error) { return map[string]any{"canManage": !admin}, nil })
		io.WriteString(b, "{\"id\":\"q\",\"op\":\"status\"}\n")
		var reply struct{ Data struct{ CanManage *bool } }
		if json.NewDecoder(b).Decode(&reply) != nil || reply.Data.CanManage == nil || *reply.Data.CanManage != admin {
			t.Fatal("wrong capability")
		}
		b.Close()
	}
}
