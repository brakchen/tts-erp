package control

import (
	"bytes"
	"encoding/binary"
	"encoding/json"
	"errors"
	"math"
	"strings"
	"sync"
	"sync/atomic"
	"time"
	"unicode/utf8"
)

var ErrInput = errors.New("INPUT_REJECTED")

type Identity struct{ SID, StreamID, Serial string }
type inputState struct {
	mu                 sync.Mutex
	opMu               sync.Mutex
	writeMu            sync.Mutex
	closed             atomic.Bool
	serial             string
	identity           Identity
	expiry             time.Time
	timer              *time.Timer
	display            Meta
	last               uint64
	down               bool
	x, y               uint32
	readerOnce         sync.Once
	msgs               chan deviceMsg
	clipboardUncertain bool
	clipboardSeq       uint64
}

func (s *Session) Done() <-chan struct{} { return s.done }
func (s *Session) Bind(id Identity, until time.Time) error {
	s.mu.Lock()
	defer s.mu.Unlock()
	if s.closed.Load() || id.Serial != s.serial || id.Serial == "" || id.SID == "" || id.StreamID == "" || s.timer != nil {
		return ErrInput
	}
	s.identity = id
	if err := s.schedule(until); err != nil {
		return err
	}
	return s.wakeDisplay()
}
func (s *Session) schedule(until time.Time) error {
	delay := time.Until(until)
	if delay <= 0 || delay > 90*time.Second {
		return ErrInput
	}
	s.expiry = until
	if s.timer != nil {
		s.timer.Stop()
	}
	s.timer = time.AfterFunc(delay, func() {
		s.mu.Lock()
		expired := !time.Now().Before(s.expiry)
		s.mu.Unlock()
		if expired {
			s.Close()
		}
	})
	return nil
}
func (s *Session) authorized(id Identity) bool {
	return !s.closed.Load() && s.identity == id && time.Now().Before(s.expiry)
}
func (s *Session) Renew(id Identity, until time.Time) error {
	s.mu.Lock()
	defer s.mu.Unlock()
	if !s.authorized(id) || until.Before(s.expiry) {
		return ErrInput
	}
	return s.schedule(until)
}
func (s *Session) write(b []byte) error {
	_, err := s.writeCount(b)
	return err
}
func (s *Session) writeCount(b []byte) (int, error) {
	s.writeMu.Lock()
	defer s.writeMu.Unlock()
	s.input.SetWriteDeadline(time.Now().Add(250 * time.Millisecond))
	n, e := s.input.Write(b)
	if e != nil || n != len(b) {
		return n, errTarget
	}
	return n, nil
}
func (s *Session) wakeDisplay() error {
	return s.write([]byte{10, 1})
}
func (s *Session) touchPacket(action byte) [32]byte {
	var b [32]byte
	b[0], b[1] = 2, action
	be := binary.BigEndian
	be.PutUint64(b[2:], ^uint64(1))
	be.PutUint32(b[10:], s.x)
	be.PutUint32(b[14:], s.y)
	be.PutUint16(b[18:], uint16(s.display.Width))
	be.PutUint16(b[20:], uint16(s.display.Height))
	if action == 0 || action == 2 {
		be.PutUint16(b[22:], 65535)
	}
	return b
}
func (s *Session) touch(action byte) error {
	b := s.touchPacket(action)
	s.down = action == 0 || action == 2
	return s.write(b[:])
}
func (s *Session) tap() error {
	// Keep DOWN and UP in a single write, using the same display and point.
	down, up := s.touchPacket(0), s.touchPacket(1)
	var pair [64]byte
	copy(pair[:32], down[:])
	copy(pair[32:], up[:])
	n, err := s.writeCount(pair[:])
	if err != nil {
		// Only a complete DOWN without any UP bytes leaves a safe boundary
		// for Close to send CANCEL. Never append to a partial control packet.
		s.down = n == len(down)
		s.closed.Store(true)
	}
	return err
}
func (s *Session) release() error {
	if s.down {
		return s.touch(3)
	}
	return nil
}
func (s *Session) changeDisplay(m Meta) error {
	s.mu.Lock()
	defer s.mu.Unlock()
	if s.closed.Load() {
		return errTarget
	}
	if e := s.release(); e != nil {
		return e
	}
	s.display = m
	return nil
}

func keyPair(code uint32) [28]byte {
	var pair [28]byte
	pair[15] = 1
	binary.BigEndian.PutUint32(pair[2:], code)
	binary.BigEndian.PutUint32(pair[16:], code)
	return pair
}

// Android input methods can compose a series of injected Latin key presses
// into another word. Send a batch literally, but keep individual keyboard
// events and numerical codes out of the clipboard.
func needsPaste(s string) bool {
	for i := 0; i < len(s); i++ {
		c := s[i]
		if c >= utf8.RuneSelf || len(s) > 1 && (c >= 'a' && c <= 'z' || c >= 'A' && c <= 'Z') {
			return true
		}
	}
	return false
}

func (s *Session) Input(id Identity, raw []byte) error {
	return s.applyInput(id, raw, false)
}

// InputWithTap is selected only for streams negotiated with a tap-v1 gateway.
func (s *Session) InputWithTap(id Identity, raw []byte) error {
	return s.applyInput(id, raw, true)
}

// Never enqueue inputs. Re-check the lease and stream inside the write lock.
func (s *Session) applyInput(id Identity, raw []byte, allowTap bool) error {
	if len(raw) > 8192 || !utf8.Valid(raw) {
		return ErrInput
	}
	var msg struct {
		Type, Key, Phase    string
		Text                json.RawMessage
		X, Y                *float64
		DisplayVersion, Seq uint64
	}
	dec := json.NewDecoder(bytes.NewReader(raw))
	dec.DisallowUnknownFields()
	if !json.Valid(raw) || dec.Decode(&msg) != nil {
		return ErrInput
	}
	s.opMu.Lock()
	defer s.opMu.Unlock()
	s.mu.Lock()
	if !s.authorized(id) || msg.Seq <= s.last || s.display.DisplayVersion == 0 {
		s.mu.Unlock()
		return ErrInput
	}
	s.last = msg.Seq
	var err error
	switch msg.Type {
	case "key":
		code := map[string]uint32{
			"back": 4, "home": 3, "recent": 187, "enter": 66, "backspace": 67,
			"delete": 112, "tab": 61, "escape": 111, "up": 19, "down": 20,
			"left": 21, "right": 22, "cursorHome": 122, "cursorEnd": 123,
			"pageUp": 92, "pageDown": 93, "insert": 124,
		}[msg.Key]
		if code == 0 || msg.Phase != "" || msg.Text != nil || msg.X != nil || msg.Y != nil || msg.DisplayVersion != 0 {
			s.mu.Unlock()
			return ErrInput
		}
		pair := keyPair(code)
		err = s.write(pair[:])
	case "touch":
		action, ok := map[string]byte{"down": 0, "move": 2, "up": 1, "cancel": 3}[msg.Phase]
		tap := allowTap && msg.Phase == "tap"
		if tap {
			action, ok = 0, true
		}
		if !ok || msg.Key != "" || msg.Text != nil || msg.DisplayVersion != s.display.DisplayVersion || msg.X == nil || msg.Y == nil || (action == 0) == s.down {
			s.mu.Unlock()
			return ErrInput
		}
		x, y := *msg.X, *msg.Y
		if x < 0 || x > 1 || y < 0 || y > 1 {
			if action == 0 || action == 2 {
				s.mu.Unlock()
				return ErrInput
			}
			action = 3
		} else {
			s.x = uint32(math.Round(x * float64(s.display.Width-1)))
			s.y = uint32(math.Round(y * float64(s.display.Height-1)))
		}
		if tap {
			err = s.tap()
		} else {
			err = s.touch(action)
		}
	case "text":
		if msg.Text == nil || msg.Key != "" || msg.Phase != "" || msg.X != nil || msg.Y != nil || msg.DisplayVersion != 0 {
			s.mu.Unlock()
			return ErrInput
		}
		var text string
		if json.Unmarshal(msg.Text, &text) != nil {
			s.mu.Unlock()
			return ErrInput
		}
		n := utf8.RuneCountInString(text)
		if n < 1 || n > 300 || strings.IndexByte(text, 0) >= 0 {
			s.mu.Unlock()
			return ErrInput
		}
		if needsPaste(text) {
			s.mu.Unlock()
			err = s.clipboardText(text)
			if err == errTarget {
				s.Close()
			}
			return err
		}
		payload := make([]byte, 5+len(text))
		payload[0] = 1
		binary.BigEndian.PutUint32(payload[1:], uint32(len(text)))
		copy(payload[5:], text)
		err = s.write(payload)
	default:
		err = ErrInput
	}
	s.mu.Unlock()
	if err == errTarget {
		s.Close()
	}
	return err
}
