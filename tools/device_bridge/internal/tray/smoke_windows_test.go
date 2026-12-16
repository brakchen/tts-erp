package tray

import (
	"github.com/lxn/win"
	native "github.com/rodrigocfd/windigo/win"
	"golang.org/x/sys/windows"
	"runtime"
	"testing"
)

func hiddenPanel(t *testing.T, dpi int) *panel {
	t.Helper()
	runtime.LockOSThread()
	h := win.CreateWindowEx(0, wide("STATIC"), wide("test"), win.WS_OVERLAPPEDWINDOW, 0, 0, 1000, 700, 0, 0, win.GetModuleHandle(nil), nil)
	if h == 0 {
		t.Fatal("parent")
	}
	s := &shell{hwnd: h, windowOnly: true}
	p, err := newPanel(s, dpi)
	if err != nil {
		t.Fatal(err)
	}
	p.layout(p.px(860), p.px(560))
	p.panel = p
	old := win.SetWindowLongPtr(h, win.GWLP_WNDPROC, windows.NewCallback(s.proc))
	if old == 0 {
		t.Fatal("message handler")
	}
	t.Cleanup(func() {
		win.SetWindowLongPtr(h, win.GWLP_WNDPROC, old)
		win.DestroyWindow(h)
		p.dispose()
		runtime.UnlockOSThread()
	})
	return p
}
func TestNativeLayout(t *testing.T) {
	for _, dpi := range []int{96, 120, 144} {
		p := hiddenPanel(t, dpi)
		p.layout(p.px(860), p.px(560))
		if p.text("devicesTab") != "设备管理" || p.text("refresh") != "刷新" {
			t.Fatal("navigation")
		}
		for _, c := range p.controls {
			rect, err := native.HWND(c.h).GetWindowRect()
			origin := win.POINT{X: rect.Left, Y: rect.Top}
			win.ScreenToClient(p.hwnd, &origin)
			if origin.X < 0 || origin.Y < 0 || int(origin.X+rect.Right-rect.Left) > p.px(860) || int(origin.Y+rect.Bottom-rect.Top) > p.px(560) {
				t.Fatal("outside", dpi, c.key, origin)
			}
			if err != nil || rect.Right <= rect.Left || rect.Bottom <= rect.Top {
				t.Fatal(c.key, rect, err)
			}
		}
	}
}
