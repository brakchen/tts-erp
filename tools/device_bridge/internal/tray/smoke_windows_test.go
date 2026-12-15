package tray

import (
	"encoding/json"
	"github.com/lxn/win"
	"github.com/wailsapp/go-webview2/pkg/edge"
	"github.com/wailsapp/go-webview2/webviewloader"
	"os"
	"os/exec"
	"runtime"
	"testing"
	"time"
)

func TestHiddenHost(t *testing.T) {
	if os.Getenv("TTS_AGENT_TRAY_SMOKE") != "1" {
		t.Skip("interactive Windows smoke only")
	}
	// WebView2 may hold profile files until the hosting process exits.
	if os.Getenv("TTS_TRAY_CHILD") != "1" {
		dir := t.TempDir()
		cmd := exec.CommandContext(t.Context(), os.Args[0], "-test.run=^TestHiddenHost$", "-test.timeout=20s")
		cmd.Env = append(os.Environ(), "LOCALAPPDATA="+dir, "TTS_TRAY_CHILD=1")
		out, err := cmd.CombinedOutput()
		for i := 0; i < 40; i++ {
			if os.RemoveAll(dir) == nil {
				break
			}
			time.Sleep(100 * time.Millisecond)
		}
		if err != nil {
			t.Fatalf("%v: %s", err, out)
		}
		return
	}
	runtime.LockOSThread()
	defer runtime.UnlockOSThread()
	win.CoInitializeEx(nil, win.COINIT_APARTMENTTHREADED)
	defer win.CoUninitialize()
	v, e := webviewloader.GetAvailableCoreWebView2BrowserVersionString("")
	if e != nil || v == "" {
		t.Fatal("runtime not available", e)
	}
	h := win.CreateWindowEx(0, wide("STATIC"), wide("TEST_tray"), win.WS_OVERLAPPEDWINDOW, 0, 0, 1024, 720, 0, 0, win.GetModuleHandle(nil), nil)
	if h == 0 {
		t.Fatal("host")
	}
	defer win.DestroyWindow(h)
	s := &shell{hwnd: h, ctx: t.Context(), messages: make(chan []byte, 10)}
	if !s.browser() {
		t.Fatal("WebView2 failed")
	}

	deadline := time.Now().Add(10 * time.Second)
	var msg win.MSG
	requests := map[string]bool{}
	rendered := false
	original := s.MessageCallback
	s.MessageCallback = func(raw string, sender *edge.ICoreWebView2, a *edge.ICoreWebView2WebMessageReceivedEventArgs) {
		if raw == "rendered" {
			source, err := a.GetSource()
			rendered = err == nil && trusted(source)
			return
		}
		var r struct{ Op string }
		if json.Unmarshal([]byte(raw), &r) == nil {
			requests[r.Op] = true
		}
		original(raw, sender, a)
	}
	for time.Now().Before(deadline) {
		if win.PeekMessage(&msg, 0, 0, 0, win.PM_REMOVE) {
			win.TranslateMessage(&msg)
			win.DispatchMessage(&msg)
		} else {
			time.Sleep(5 * time.Millisecond)
		}
		if rendered {
			return
		}
		if len(s.messages) >= 3 && requests["status"] && requests["devices"] && requests["config.show"] {
			for len(s.messages) > 0 {
				data := <-s.messages
				s.Eval("window.agentReply?.(" + string(data) + ")")
			}
			s.Eval(`if(document.querySelector("header").offsetHeight>0 &&
              document.querySelector("#state").innerText!=="连接本机服务中" &&
              (document.querySelector("#feedback").innerText || !document.querySelector("#content").hidden))
              window.chrome.webview.postMessage("rendered")`)
		}
	}
	t.Fatal("WebView2 page did not render a status or diagnostic", requests)
}

func TestEmbeddedNavigation(t *testing.T) {
	if !allowedNavigation(embeddedURI) || trusted(embeddedURI) {
		t.Fatal("document and message origins must be checked separately")
	}
	for _, uri := range []string{embeddedURI + "A", "data:text/html;charset=utf-8;base64,PGgxPg==", "https://example.invalid", "file:///C:/untrusted.html", "about:blank#changed"} {
		if allowedNavigation(uri) {
			t.Fatal("unexpected navigation allowed")
		}
	}
}
func TestTrayCommands(t *testing.T) {
	for _, tt := range []struct {
		manage, online bool
		want           []uint32
	}{
		{false, false, []uint32{1, 5, 4}}, {false, true, []uint32{1, 5, 3, 4}}, {true, true, []uint32{1, 2, 3, 4}},
	} {
		got := trayCommands(tt.manage, tt.online)
		if len(got) != len(tt.want) {
			t.Fatal(got)
		}
		for i, v := range got {
			if v != tt.want[i] {
				t.Fatal(got)
			}
		}
	}
}
