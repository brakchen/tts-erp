package control

import (
	"fmt"
	"io"
	"net"
	"strconv"
	"strings"
	"testing"
	"time"
)

func command(c net.Conn) string {
	var raw [4]byte
	if _, e := io.ReadFull(c, raw[:]); e != nil {
		return ""
	}
	n, _ := strconv.ParseUint(string(raw[:]), 16, 16)
	buf := make([]byte, n)
	io.ReadFull(c, buf)
	return string(buf)
}
func TestPin(t *testing.T) {
	for _, tc := range []struct {
		addr, actual string
		ok           bool
	}{
		{"TEST0001", "TEST0001", true},
		{"192.168.1.5:5555", "TEST0001", true},
		{"192.168.1.5:5555", "TEST0002", false},
	} {
		listener, e := net.Listen("tcp", "127.0.0.1:0")
		if e != nil {
			t.Fatal(e)
		}
		defer listener.Close()
		done := make(chan bool, 1)
		go func() {
			accept := func(expected string) net.Conn {
				c, e := listener.Accept()
				if e != nil {
					return nil
				}
				c.SetDeadline(time.Now().Add(time.Second))
				if command(c) != expected {
					c.Close()
					return nil
				}
				return c
			}
			first := accept("host:devices-l")
			if first == nil {
				done <- false
				return
			}
			list := tc.addr + " device transport_id:9\nTEST0002 device transport_id:10\n"
			fmt.Fprintf(first, "OKAY%04x%s", len(list), list)
			first.Close()
			c := accept("host:transport-id:9")
			if c == nil {
				done <- false
				return
			}
			io.WriteString(c, "OKAY")
			if command(c) != "shell:getprop ro.serialno" {
				c.Close()
				done <- false
				return
			}
			io.WriteString(c, "OKAY"+tc.actual+"\n")
			c.Close()
			if tc.ok {
				gone := accept("host:transport-id:9")
				if gone == nil {
					done <- false
					return
				}
				io.WriteString(gone, "FAIL")
				gone.Close()
			}
			done <- true
		}()
		target, e := pin(t.Context(), listener.Addr().(*net.TCPAddr).Port, "TEST0001", tc.addr)
		if (e == nil) != tc.ok {
			t.Fatal(tc, e)
		}
		if tc.ok {
			if _, e = target.open(t.Context(), "sync:"); e == nil {
				t.Fatal("disconnected target accepted")
			}
		}
		select {
		case ok := <-done:
			if !ok {
				t.Fatal("wrong transport")
			}
		case <-time.After(3 * time.Second):
			t.Fatal("timeout")
		}
	}
}
func TestWakeAndroid(t *testing.T) {
	for _, tc := range []struct {
		reply string
		ok    bool
	}{
		{"TTS_WAKEUP_OK\n", true},
		{"Permission denied\n", false},
	} {
		listener, e := net.Listen("tcp", "127.0.0.1:0")
		if e != nil {
			t.Fatal(e)
		}
		done := make(chan bool, 1)
		go func() {
			defer listener.Close()
			c, e := listener.Accept()
			if e != nil {
				done <- false
				return
			}
			defer c.Close()
			c.SetDeadline(time.Now().Add(time.Second))
			if command(c) != "host:transport-id:9" {
				done <- false
				return
			}
			io.WriteString(c, "OKAY")
			if command(c) != "shell:su -c 'input keyevent 224; wm dismiss-keyguard' && echo TTS_WAKEUP_OK" {
				done <- false
				return
			}
			io.WriteString(c, "OKAY"+tc.reply)
			done <- true
		}()
		target := transport{addr: listener.Addr().String(), id: "9"}
		if e = target.wake(t.Context()); (e == nil) != tc.ok {
			t.Fatal(tc, e)
		}
		if ok := <-done; !ok {
			t.Fatal("wrong wake command")
		}
	}
}

func TestScrcpyCommand(t *testing.T) {
	path := "/data/local/tmp/tts-01234567.jar"
	cmd := scrcpyCommand(path, "01234567", false)
	want := "shell:CLASSPATH=" + path + " app_process / com.genymobile.scrcpy.Server " + Version + " scid=01234567 tunnel_forward=true audio=false control=true clipboard_autosync=false video_codec=h264 max_size=832 video_bit_rate=560000 max_fps=16 video_codec_options=frame-rate=16,i-frame-interval=1 send_device_meta=false send_codec_meta=false send_frame_meta=true send_dummy_byte=true"
	if cmd != want {
		t.Fatal(cmd)
	}
	if strings.Contains(cmd, "su -c") {
		t.Fatal("scrcpy must run as shell for clipboard access")
	}
	low := scrcpyCommand(path, "01234567", true)
	if low != strings.Replace(want,
		"max_size=832 video_bit_rate=560000 max_fps=16 video_codec_options=frame-rate=16",
		"max_size=672 video_bit_rate=320000 max_fps=12 video_codec_options=frame-rate=12", 1) {
		t.Fatal(low)
	}
}

func TestTruncatedDisconnect(t *testing.T) {
	video, peer := net.Pipe()
	input, other := net.Pipe()
	defer other.Close()
	s := Session{video: video, input: input, done: make(chan struct{})}
	peer.Close()
	if _, _, e := s.Read(); e == nil {
		t.Fatal("truncated")
	}
	s.Close()
	other.SetReadDeadline(time.Now().Add(time.Second))
	if _, e := other.Read(make([]byte, 1)); e != io.EOF {
		t.Fatal(e)
	}
}

func TestUploadStats(t *testing.T) {
	var s Session
	s.RecordUpload(8, false, time.Millisecond)
	s.RecordUpload(2048, true, 47*time.Millisecond)
	s.RecordUpload(1016, false, 11*time.Millisecond)
	if kib, keys, peak := s.UploadStats(); kib != 3 || keys != 1 || peak != 47 {
		t.Fatal(kib, keys, peak)
	}
}

func TestSessionCountsOnlyActualFrames(t *testing.T) {
	source, peer := net.Pipe()
	defer peer.Close()
	s := Session{video: source, done: make(chan struct{})}
	defer s.Close()
	go func() {
		peer.Write(packet(configFlag, "000000016764001eacd940a02ff97011000003000100000300320f162d960000000168ebe3cb22c0"))
		peer.Write(packet(1, "00000141ab"))
		peer.Write(packet(keyFlag|25, "000000016588"))
		peer.Write(packet(26, "00000141ab"))
	}()
	for _, want := range []int{0, 0, 1, 2} {
		if _, _, err := s.Read(); err != nil || s.FrameCount() != want {
			t.Fatal(err, s.FrameCount())
		}
	}
}

type observeDeadline struct {
	net.Conn
	next chan time.Time
}

func (d observeDeadline) SetReadDeadline(v time.Time) error {
	d.next <- v
	return d.Conn.SetReadDeadline(v)
}
func TestStillFrame(t *testing.T) {
	a, b := net.Pipe()
	defer b.Close()
	deadlines := make(chan time.Time, 2)
	s := Session{video: observeDeadline{a, deadlines}, done: make(chan struct{})}
	defer s.Close()
	s.decoder.meta.DisplayVersion = 1
	done := make(chan struct{})
	go func() { defer close(done); s.Read() }()
	if !(<-deadlines).IsZero() {
		t.Fatal("idle frame incorrectly timed out")
	}
	if _, err := b.Write([]byte{0}); err != nil {
		t.Fatal(err)
	}
	if (<-deadlines).IsZero() {
		t.Fatal("partial frame unbounded")
	}
	s.Close()
	select {
	case <-done:
	case <-time.After(time.Second):
		t.Fatal("close did not unblock")
	}
}
