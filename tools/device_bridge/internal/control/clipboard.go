package control

import (
	"bufio"
	"encoding/binary"
	"errors"
	"io"
	"time"
)

const (
	deviceMsgClipboard = 0
	deviceMsgAck       = 1
	deviceMsgUHID      = 2

	controlGetClipboard = 8
	controlSetClipboard = 9

	keycodePaste = 279

	maxClipboardBytes = (1 << 18) - 5

	clipboardSaveTimeout    = 250 * time.Millisecond
	clipboardOpTimeout      = 600 * time.Millisecond
	clipboardRestoreTimeout = 250 * time.Millisecond
	clipboardPasteDelay     = 150 * time.Millisecond
)

var errClipboardTimeout = errors.New("clipboard response timeout")

type deviceMsg struct {
	kind byte
	seq  uint64
	text string
}

func (s *Session) ensureClipboardReader() {
	s.readerOnce.Do(func() {
		s.msgs = make(chan deviceMsg, 16)
		go s.readClipboardLoop()
	})
}

func (s *Session) readClipboardLoop() {
	defer close(s.msgs)
	r := bufio.NewReader(s.input)
	for {
		typ, err := r.ReadByte()
		if err != nil {
			return
		}
		var msg deviceMsg
		switch typ {
		case deviceMsgClipboard:
			var size [4]byte
			if _, err := io.ReadFull(r, size[:]); err != nil {
				return
			}
			n := binary.BigEndian.Uint32(size[:])
			if n > maxClipboardBytes {
				return
			}
			buf := make([]byte, n)
			if _, err := io.ReadFull(r, buf); err != nil {
				return
			}
			msg = deviceMsg{kind: deviceMsgClipboard, text: string(buf)}
		case deviceMsgAck:
			var seq [8]byte
			if _, err := io.ReadFull(r, seq[:]); err != nil {
				return
			}
			msg = deviceMsg{kind: deviceMsgAck, seq: binary.BigEndian.Uint64(seq[:])}
		case deviceMsgUHID:
			var header [4]byte
			if _, err := io.ReadFull(r, header[:]); err != nil {
				return
			}
			if _, err := io.CopyN(io.Discard, r, int64(binary.BigEndian.Uint16(header[2:]))); err != nil {
				return
			}
			continue
		default:
			return
		}
		select {
		case s.msgs <- msg:
		case <-s.done:
			return
		}
	}
}

func (s *Session) waitDeviceMsg(timeout time.Duration, match func(deviceMsg) bool) (deviceMsg, error) {
	timer := time.NewTimer(timeout)
	defer timer.Stop()
	for {
		if s.closed.Load() {
			return deviceMsg{}, ErrInput
		}
		select {
		case msg, ok := <-s.msgs:
			if !ok {
				return deviceMsg{}, ErrInput
			}
			if match(msg) {
				return msg, nil
			}
		case <-s.done:
			return deviceMsg{}, ErrInput
		case <-timer.C:
			return deviceMsg{}, errClipboardTimeout
		}
	}
}

func (s *Session) getClipboard(timeout time.Duration) (string, error) {
	if s.closed.Load() {
		return "", ErrInput
	}
	if err := s.write([]byte{controlGetClipboard, 0}); err != nil {
		return "", err
	}
	msg, err := s.waitDeviceMsg(timeout, func(m deviceMsg) bool { return m.kind == deviceMsgClipboard })
	if err != nil {
		return "", err
	}
	return msg.text, nil
}

func (s *Session) setClipboard(seq uint64, text string) error {
	payload := make([]byte, 14+len(text))
	payload[0] = controlSetClipboard
	binary.BigEndian.PutUint64(payload[1:], seq)
	binary.BigEndian.PutUint32(payload[10:], uint32(len(text)))
	copy(payload[14:], text)
	return s.write(payload)
}

func (s *Session) waitClipboardAck(seq uint64, timeout time.Duration) error {
	_, err := s.waitDeviceMsg(timeout, func(m deviceMsg) bool {
		return m.kind == deviceMsgAck && m.seq == seq
	})
	return err
}

// clipboardText runs under opMu. It waits without holding s.mu so that Close,
// Renew and display changes are not blocked by device round-trips.
func (s *Session) clipboardText(text string) error {
	s.ensureClipboardReader()
	if s.closed.Load() {
		return ErrInput
	}
	oldKnown := false
	oldText := ""
	if !s.clipboardUncertain {
		old, err := s.getClipboard(clipboardSaveTimeout)
		switch {
		case err == nil:
			oldKnown = true
			oldText = old
		case errors.Is(err, errClipboardTimeout):
			s.clipboardUncertain = true
		case err == errTarget:
			return errTarget
		default:
			return ErrInput
		}
	}
	s.clipboardSeq++
	seq := s.clipboardSeq
	if err := s.setClipboard(seq, text); err != nil {
		return err
	}
	if err := s.waitClipboardAck(seq, clipboardOpTimeout); err != nil {
		if errors.Is(err, errClipboardTimeout) {
			s.clipboardUncertain = true
		}
		return ErrInput
	}
	// The ack is ordered after any stale device response, so pending clipboard
	// messages have been drained by the wait above.
	s.clipboardUncertain = false
	current, err := s.getClipboard(clipboardOpTimeout)
	if err != nil {
		if errors.Is(err, errClipboardTimeout) {
			s.clipboardUncertain = true
		}
		if err == errTarget {
			return errTarget
		}
		return ErrInput
	}
	if current != text {
		return ErrInput
	}
	if s.closed.Load() {
		return ErrInput
	}
	pair := keyPair(keycodePaste)
	if err := s.write(pair[:]); err != nil {
		return err
	}
	timer := time.NewTimer(clipboardPasteDelay)
	select {
	case <-timer.C:
	case <-s.done:
		timer.Stop()
		return ErrInput
	}
	if oldKnown && oldText != text {
		current, err := s.getClipboard(clipboardRestoreTimeout)
		switch {
		case err == nil:
			if current == text {
				if err := s.setClipboard(0, oldText); err != nil {
					return err
				}
			}
		case errors.Is(err, errClipboardTimeout):
			s.clipboardUncertain = true
		case err == errTarget:
			return errTarget
		}
	}
	return nil
}
