package localapi

import (
	"bufio"
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"io"
	"io/fs"
	"net"
	"time"
	"unicode/utf8"
)

const Limit = 128 * 1024

type Request struct {
	ID      string          `json:"id"`
	Op      string          `json:"op"`
	Version *int64          `json:"expectedVersion,omitempty"`
	Args    json.RawMessage `json:"args,omitempty"`
}
type Handler func(context.Context, Request) (any, error)

func Decode(b []byte, out any) error {
	if !utf8.Valid(b) {
		return errors.New("INVALID_REQUEST")
	}
	dec := json.NewDecoder(bytes.NewReader(b))
	dec.DisallowUnknownFields()
	if dec.Decode(out) != nil || dec.Decode(new(any)) != io.EOF {
		return errors.New("INVALID_REQUEST")
	}
	return nil
}
func Handle(parent context.Context, c net.Conn, peer func(net.Conn) (bool, error), h Handler) {
	defer c.Close()
	ctx, cancel := context.WithTimeout(parent, 5*time.Second)
	defer cancel()
	c.SetDeadline(time.Now().Add(5 * time.Second))
	var r Request
	send := func(data any, code string) {
		reply := map[string]any{"id": r.ID, "data": data}
		if code != "" {
			reply = map[string]any{"id": r.ID, "error": map[string]string{"code": code}}
		}
		b, e := json.Marshal(reply)
		if e != nil || len(b) > Limit {
			b, _ = json.Marshal(map[string]any{"id": r.ID, "error": map[string]string{"code": "TOO_LARGE"}})
		}
		c.Write(append(b, '\n'))
	}
	line, e := bufio.NewReaderSize(c, Limit+1).ReadSlice('\n')
	if e != nil || len(line) > Limit || Decode(line, &r) != nil || r.ID == "" || len(r.ID) > 80 {
		r.ID = ""
		send(nil, "INVALID_REQUEST")
		return
	}
	admin, err := peer(c)
	if err != nil {
		send(nil, "FORBIDDEN")
		return
	}
	if !admin {
		switch r.Op {
		case "status", "devices", "config.show", "logs", "update.check", "update.defer", "update.editing", "pause", "disconnect":
		default:
			send(nil, "FORBIDDEN")
			return
		}
	}
	data, err := h(ctx, r)
	if err != nil {
		send(nil, err.Error())
		return
	}
	if status, ok := data.(map[string]any); ok && r.Op == "status" {
		status["canManage"] = admin
	}
	send(data, "")
}
func Serve(ctx context.Context, l net.Listener, h Handler) error {
	defer l.Close()
	stop := context.AfterFunc(ctx, func() { l.Close() })
	defer stop()
	slots := make(chan struct{}, 16)
	for {
		c, e := l.Accept()
		if e != nil {
			return e
		}
		select {
		case slots <- struct{}{}:
			go func() { defer func() { <-slots }(); Handle(ctx, c, Peer, h) }()
		default:
			c.Close()
		}
	}
}
func Call(ctx context.Context, r Request) (json.RawMessage, error) {
	c, e := dial(ctx)
	if errors.Is(e, fs.ErrPermission) {
		return nil, errors.New("FORBIDDEN")
	}
	if e != nil {
		return nil, errors.New("SERVICE_UNAVAILABLE")
	}
	defer c.Close()
	c.SetDeadline(time.Now().Add(5 * time.Second))
	b, e := json.Marshal(r)
	if e != nil || len(b) >= Limit {
		return nil, errors.New("INVALID_REQUEST")
	}
	if _, e = c.Write(append(b, '\n')); e != nil {
		return nil, errors.New("SERVICE_UNAVAILABLE")
	}
	line, e := bufio.NewReaderSize(c, Limit+1).ReadSlice('\n')
	if e != nil || len(line) > Limit || !json.Valid(line) {
		return nil, errors.New("RECHECK_STATUS")
	}
	var reply struct{ ID string }
	if json.Unmarshal(line, &reply) != nil || reply.ID != r.ID {
		return nil, errors.New("RECHECK_STATUS")
	}
	return json.RawMessage(line), nil
}
