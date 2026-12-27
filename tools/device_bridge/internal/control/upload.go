package control

import (
	"io"
	"sync"
)

// Keep consuming the encoder when a network write stalls. Otherwise old
// pictures accumulate inside ADB, outside the gateway's viewer window.
type Upload struct {
	*Session
	mu      sync.Mutex
	ready   chan struct{}
	pending []picture
	bytes   int
}

type picture struct {
	meta  *Meta
	frame []byte
}

// ForUpload transfers ownership of the sole video reader to the pump.
func (s *Session) ForUpload() *Upload {
	u := &Upload{Session: s, ready: make(chan struct{}, 1)}
	go func() {
		defer s.Close()
		for {
			meta, frame, err := s.Read()
			if err != nil || (len(frame) != 0 && !u.offer(meta, frame)) {
				return
			}
		}
	}()
	return u
}

func (u *Upload) offer(meta *Meta, frame []byte) bool {
	u.mu.Lock()
	defer u.mu.Unlock()
	// Drop only whole obsolete chains. A config still waiting to be sent
	// must precede its key, even when that key replaces an older one.
	if len(u.pending) > 0 && (meta != nil || frame[0] == 2) {
		var keep []picture
		u.bytes = 0
		if meta == nil && u.pending[0].meta != nil {
			keep = append(keep, u.pending[0])
			u.bytes = len(keep[0].frame)
		}
		u.skipped.Add(uint32(len(u.pending) - len(keep)))
		u.pending = keep
	}
	if len(u.pending) >= 128 || u.bytes+len(frame) > 8<<20 {
		return false
	}
	u.pending = append(u.pending, picture{meta, frame})
	u.bytes += len(frame)
	select {
	case u.ready <- struct{}{}:
	default:
	}
	return true
}

func (u *Upload) Read() (*Meta, []byte, error) {
	for !u.closed.Load() {
		u.mu.Lock()
		if len(u.pending) > 0 {
			item := u.pending[0]
			u.pending[0] = picture{}
			u.pending = u.pending[1:]
			u.bytes -= len(item.frame)
			u.mu.Unlock()
			return item.meta, item.frame, nil
		}
		u.mu.Unlock()
		select {
		case <-u.ready:
		case <-u.Done():
			return nil, nil, io.EOF
		}
	}
	return nil, nil, io.EOF
}

func (s *Session) SkippedPackets() int { return int(s.skipped.Load()) }
