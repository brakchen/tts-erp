package control

import (
	"bufio"
	"context"
	"crypto/rand"
	"crypto/sha256"
	"encoding/binary"
	"errors"
	"fmt"
	"io"
	"net"
	"os"
	"path/filepath"
	"regexp"
	"strconv"
	"strings"
	"sync"
	"sync/atomic"
	"time"

	"github.com/brakchen/tts-erp/tools/device_bridge/internal/adb"
)

var errTarget = errors.New("DEVICE_UNAVAILABLE")
var serialPattern = regexp.MustCompile("^[A-Za-z0-9]{4,64}$")

type transport struct{ addr, id string }

func (t transport) open(ctx context.Context, service string) (net.Conn, error) {
	c, e := (&net.Dialer{Timeout: 2 * time.Second}).DialContext(ctx, "tcp", t.addr)
	if e != nil {
		return nil, errTarget
	}
	stop := context.AfterFunc(ctx, func() { c.Close() })
	defer stop()
	c.SetDeadline(time.Now().Add(3 * time.Second))
	commands := []string{service}
	if t.id != "" {
		commands = []string{"host:transport-id:" + t.id, service}
	}
	for _, cmd := range commands {
		var reply [4]byte
		if _, e = fmt.Fprintf(c, "%04x%s", len(cmd), cmd); e == nil {
			_, e = io.ReadFull(c, reply[:])
		}
		if e != nil || string(reply[:]) != "OKAY" {
			c.Close()
			return nil, errTarget
		}
	}
	return c, nil
}

func pin(ctx context.Context, port int, serial, target string) (transport, error) {
	var t transport
	if !serialPattern.MatchString(serial) {
		return t, errTarget
	}
	if target != serial {
		if addr, e := adb.Endpoint(target); e != nil || addr != target {
			return t, errTarget
		}
	}
	if port == 0 {
		port = 5037
	}
	t.addr = net.JoinHostPort("127.0.0.1", strconv.Itoa(port))
	c, e := t.open(ctx, "host:devices-l")
	if e != nil {
		return t, e
	}
	defer c.Close()
	var raw [4]byte
	if _, e = io.ReadFull(c, raw[:]); e != nil {
		return t, errTarget
	}
	size, e := strconv.ParseUint(string(raw[:]), 16, 16)
	if e != nil {
		return t, errTarget
	}
	data := make([]byte, size)
	if _, e = io.ReadFull(c, data); e != nil {
		return t, errTarget
	}
	for _, line := range strings.Split(string(data), "\n") {
		fields := strings.Fields(line)
		if len(fields) < 3 || fields[0] != target || fields[1] != "device" {
			continue
		}
		for _, v := range fields[2:] {
			if id, ok := strings.CutPrefix(v, "transport_id:"); ok {
				n, e := strconv.ParseUint(id, 10, 64)
				if e != nil || n == 0 || t.id != "" {
					return t, errTarget
				}
				t.id = strconv.FormatUint(n, 10)
			}
		}
	}
	if t.id == "" {
		return t, errTarget
	}
	check, e := t.open(ctx, "shell:getprop ro.serialno")
	if e != nil {
		return t, e
	}
	defer check.Close()
	actual, e := io.ReadAll(io.LimitReader(check, 128))
	if e != nil || strings.TrimSpace(string(actual)) != serial {
		return t, errTarget
	}
	return t, nil
}

func (t transport) push(ctx context.Context, path string, data []byte) error {
	c, e := t.open(ctx, "sync:")
	if e != nil {
		return e
	}
	defer c.Close()
	write := func(id string, b []byte) error {
		h := binary.LittleEndian.AppendUint32([]byte(id), uint32(len(b)))
		_, e := c.Write(append(h, b...))
		return e
	}
	if e = write("SEND", []byte(path+",33152")); e != nil {
		return errTarget
	}
	for len(data) > 0 {
		n := min(len(data), 65536)
		if e = write("DATA", data[:n]); e != nil {
			return errTarget
		}
		data = data[n:]
	}
	if _, e = c.Write(binary.LittleEndian.AppendUint32([]byte("DONE"), uint32(time.Now().Unix()))); e != nil {
		return errTarget
	}
	var status [8]byte
	if _, e = io.ReadFull(c, status[:]); e != nil || string(status[:4]) != "OKAY" {
		return errTarget
	}
	return nil
}

func (t transport) wake(ctx context.Context) error {
	c, e := t.open(ctx, "shell:su -c 'input keyevent 224; wm dismiss-keyguard' && echo TTS_WAKEUP_OK")
	if e != nil {
		return e
	}
	defer c.Close()
	output, e := io.ReadAll(io.LimitReader(c, 128))
	if e != nil || strings.TrimSpace(string(output)) != "TTS_WAKEUP_OK" {
		return errTarget
	}
	return nil
}

func scrcpyCommand(path, id string, lowBandwidth bool) string {
	// Run as shell (uid 2000), not root: Android 9 ClipboardService rejects
	// clipboard reads/writes whose binder uid does not own com.android.shell.
	// Limit traffic before it enters ADB or TCP. Set the codec's nominal FPS
	// too: older encoders derive the keyframe interval from this value.
	video := "video_codec=h264 max_size=832 video_bit_rate=560000 max_fps=16 video_codec_options=frame-rate=16,i-frame-interval=1"
	if lowBandwidth {
		// A reconnect should not immediately recreate the original congestion.
		video = "video_codec=h264 max_size=672 video_bit_rate=320000 max_fps=12 video_codec_options=frame-rate=12,i-frame-interval=1"
	}
	return "shell:CLASSPATH=" + path + " app_process / com.genymobile.scrcpy.Server " + Version + " scid=" + id + " tunnel_forward=true audio=false control=true clipboard_autosync=false " + video + " send_device_meta=false send_codec_meta=false send_frame_meta=true send_dummy_byte=true"
}

type Session struct {
	inputState
	video, input, process net.Conn
	closeOnce             sync.Once
	decoder               Decoder
	frames                *bufio.Reader
	done                  chan struct{}
	frameCount            atomic.Uint32
	skipped               atomic.Uint32
	directBytes           atomic.Uint64
	sentBytes             atomic.Uint64
	keyframes             atomic.Uint32
	peakWriteMS           atomic.Uint32
}

// FrameCount counts actual video frames, excluding codec configuration.
func (s *Session) FrameCount() int { return int(s.frameCount.Load()) }

func (s *Session) RecordDirect(size int) { s.directBytes.Add(uint64(size)) }
func (s *Session) DirectKiB() int        { return int(s.directBytes.Load() >> 10) }

// The stream has one writer. Teardown may read the counters concurrently.
// A successful socket write does not imply the viewer painted this frame.
func (s *Session) RecordUpload(size int, key bool, elapsed time.Duration) {
	s.sentBytes.Add(uint64(size))
	if key {
		s.keyframes.Add(1)
	}
	if ms := uint32(elapsed.Milliseconds()); ms > s.peakWriteMS.Load() {
		s.peakWriteMS.Store(ms)
	}
}

func (s *Session) UploadStats() (kib, keys, peakMS int) {
	return int(s.sentBytes.Load() >> 10), int(s.keyframes.Load()), int(s.peakWriteMS.Load())
}

func (s *Session) Close() {
	s.closed.Store(true)
	s.closeOnce.Do(func() {
		s.mu.Lock()
		if s.timer != nil {
			s.timer.Stop()
		}
		_ = s.release()
		s.mu.Unlock()
		close(s.done)
		for _, c := range []net.Conn{s.input, s.video, s.process} {
			if c != nil {
				c.Close()
			}
		}
	})
}
func (s *Session) Read() (*Meta, []byte, error) {
	if s.frames == nil {
		s.frames = bufio.NewReader(s.video)
	}
	// After a keyframe scrcpy may stay silent on a static screen. Lease expiry,
	// cancellation and device removal close the socket independently.
	if s.decoder.meta.DisplayVersion > 0 && !s.decoder.waiting {
		s.video.SetReadDeadline(time.Time{})
		if _, err := s.frames.Peek(1); err != nil {
			s.Close()
			return nil, nil, err
		}
	}
	s.video.SetReadDeadline(time.Now().Add(15 * time.Second))
	m, b, e := s.decoder.Read(s.frames)
	if e == nil && m != nil {
		e = s.changeDisplay(*m)
	}
	if e != nil {
		s.Close()
	} else if len(b) > 0 && m == nil {
		s.frameCount.Add(1)
	}
	return m, b, e
}

// Keep the existing error code on the wire, and expose only a fixed stage
// to the local diagnostics. Never retain device or driver response data.
type OpenError struct {
	Stage string
	error
}

func (e *OpenError) Unwrap() error { return e.error }

// Open uses only the authorized serial and the scanner's local snapshot.
// No device enumeration or fallback takes place after the transport is pinned.
func Open(parent context.Context, port int, serial string, targets map[string]string, lowBandwidth bool) (*Session, error) {
	ctx, cancel := context.WithTimeout(parent, 12*time.Second)
	defer cancel()
	t, e := pin(ctx, port, serial, targets[serial])
	if e != nil {
		return nil, &OpenError{"pin", e}
	}
	_ = t.wake(ctx)
	exe, e := os.Executable()
	if e != nil {
		return nil, &OpenError{"asset", errTarget}
	}
	jar, e := os.ReadFile(filepath.Join(filepath.Dir(exe), "assets", "scrcpy-server-v"+Version))
	if e != nil || fmt.Sprintf("%x", sha256.Sum256(jar)) != SHA256 {
		return nil, &OpenError{"asset", errors.New("SERVER_ASSET_INVALID")}
	}
	var seed [4]byte
	rand.Read(seed[:])
	seed[0] &= 127
	id := fmt.Sprintf("%x", seed)
	path := "/data/local/tmp/tts-" + id + ".jar"
	if e = t.push(ctx, path, jar); e != nil {
		return nil, &OpenError{"push", e}
	}
	proc, e := t.open(ctx, scrcpyCommand(path, id, lowBandwidth))
	if e != nil {
		return nil, &OpenError{"launch", e}
	}
	proc.SetDeadline(time.Time{})
	s := &Session{inputState: inputState{serial: serial}, process: proc, done: make(chan struct{})}
	socket := "localabstract:scrcpy_" + id
	for ctx.Err() == nil {
		video, e := t.open(ctx, socket)
		if e == nil {
			var dummy [1]byte
			if _, e = io.ReadFull(video, dummy[:]); e == nil && dummy[0] == 0 {
				s.video = video
				break
			}
			video.Close()
		}
		time.Sleep(100 * time.Millisecond)
	}
	if s.video == nil {
		s.Close()
		return nil, &OpenError{"video", errTarget}
	}
	s.input, e = t.open(ctx, socket)
	if e != nil || ctx.Err() != nil {
		s.Close()
		return nil, &OpenError{"input", errTarget}
	}
	s.video.SetDeadline(time.Time{})
	s.input.SetDeadline(time.Time{})
	go func() { io.Copy(io.Discard, proc); s.Close() }()
	go func() {
		select {
		case <-parent.Done():
			s.Close()
		case <-s.done:
		}
	}()
	return s, nil
}
