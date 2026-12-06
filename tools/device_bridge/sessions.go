package main

import (
	"sync"
	"time"

	"github.com/gorilla/websocket"
)

// sessionEntry groups the WebSocket connections that share one ERP-issued
// control session id. A force takeover closes every socket of the same device
// serial except the new session id.
type sessionEntry struct {
	serial string
	conns  map[*websocket.Conn]struct{}
}

type sessionRegistry struct {
	mu       sync.Mutex
	sessions map[string]*sessionEntry
}

func newSessionRegistry() *sessionRegistry {
	return &sessionRegistry{sessions: make(map[string]*sessionEntry)}
}

func (r *sessionRegistry) add(sid, serial string, conn *websocket.Conn) {
	if sid == "" || serial == "" {
		return
	}
	r.mu.Lock()
	defer r.mu.Unlock()
	entry, ok := r.sessions[sid]
	if !ok {
		entry = &sessionEntry{serial: serial, conns: make(map[*websocket.Conn]struct{})}
		r.sessions[sid] = entry
	}
	entry.conns[conn] = struct{}{}
}

func (r *sessionRegistry) remove(sid string, conn *websocket.Conn) {
	if sid == "" {
		return
	}
	r.mu.Lock()
	defer r.mu.Unlock()
	entry, ok := r.sessions[sid]
	if !ok {
		return
	}
	delete(entry.conns, conn)
	if len(entry.conns) == 0 {
		delete(r.sessions, sid)
	}
}

// closeSessions closes every connection of serial except exceptSid with close
// code 4001 and returns the number of sockets closed.
func (r *sessionRegistry) closeSessions(serial, exceptSid string) int {
	var targets []*websocket.Conn

	r.mu.Lock()
	for sid, entry := range r.sessions {
		if entry.serial != serial || sid == exceptSid {
			continue
		}
		for conn := range entry.conns {
			targets = append(targets, conn)
		}
		delete(r.sessions, sid)
	}
	r.mu.Unlock()

	for _, conn := range targets {
		// WriteControl is safe to call concurrently with the relay writer.
		_ = conn.WriteControl(
			websocket.CloseMessage,
			websocket.FormatCloseMessage(4001, "control preempted"),
			time.Now().Add(time.Second),
		)
		_ = conn.UnderlyingConn().Close()
	}
	return len(targets)
}
