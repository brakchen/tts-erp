package tray

import (
	"github.com/lxn/win"
	"github.com/wailsapp/go-webview2/webviewloader"
	"os"
	"runtime"
	"testing"
)

func TestHiddenHost(t *testing.T) {
	if os.Getenv("TTS_AGENT_TRAY_SMOKE") != "1" {
		t.Skip("interactive Windows smoke only")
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
}
