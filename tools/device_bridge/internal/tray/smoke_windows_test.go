package tray

import (
	"github.com/lxn/win"
	native "github.com/rodrigocfd/windigo/win"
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
	t.Cleanup(func() { win.DestroyWindow(h); p.dispose(); runtime.UnlockOSThread() })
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
			if err != nil || rect.Right <= rect.Left || rect.Bottom <= rect.Top {
				t.Fatal(c.key, rect, err)
			}
		}
	}
}
