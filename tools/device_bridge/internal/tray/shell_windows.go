package tray

import (
	"context"
	_ "embed"
	"encoding/json"
	"errors"
	"github.com/brakchen/tts-erp/tools/device_bridge/internal/localapi"
	"github.com/lxn/win"
	"github.com/wailsapp/go-webview2/pkg/edge"

	"github.com/wailsapp/go-webview2/webviewloader"
	"golang.org/x/sys/windows"
	"os"
	"path/filepath"
	"runtime"
	"time"
	"unsafe"
)

//go:embed index.html
var page string

const title = "TTS ERP · 安卓设备助手"
const notify = win.WM_APP + 1
const update = win.WM_APP + 2
const openWindow = win.WM_APP + 3

func wide(s string) *uint16 { p, _ := windows.UTF16PtrFromString(s); return p }

type shell struct {
	*edge.Chromium
	hwnd     win.HWND
	icon     win.NOTIFYICONDATA
	taskbar  uint32
	messages chan []byte
	ready    bool
	ctx      context.Context
}

func (s *shell) browser() bool {
	if version, err := webviewloader.GetAvailableCoreWebView2BrowserVersionString(""); err != nil || version == "" {
		return false
	}
	b := edge.NewChromium()
	base, e := os.UserCacheDir()
	if e != nil {
		return false
	}
	b.DataPath = filepath.Join(base, "TtsDeviceAgent", "WebView2")
	b.SetErrorCallback(func(error) {})
	if !b.Embed(uintptr(s.hwnd)) {
		return false
	}
	settings, err := b.GetSettings()
	if err != nil {
		return false
	}
	settings.PutAreDevToolsEnabled(false)
	settings.PutAreDefaultContextMenusEnabled(false)
	settings.PutAreHostObjectsAllowed(false)
	b.AllowExternalDrag(false)
	b.PutIsPasswordAutosaveEnabled(false)
	b.PutIsGeneralAutofillEnabled(false)
	core, e := b.GetController().GetCoreWebView2()
	if e != nil {
		return false
	}
	if !restrictNavigation(core) {
		return false
	}
	s.Chromium = b
	b.MessageCallback = func(msg string, _ *edge.ICoreWebView2, a *edge.ICoreWebView2WebMessageReceivedEventArgs) {
		source, e := a.GetSource()
		if e != nil || !trusted(source) || len(msg) > localapi.Limit {
			return
		}
		var req localapi.Request
		if localapi.Decode([]byte(msg), &req) != nil {
			return
		}
		switch req.Op {
		case "hide":
			win.ShowWindow(s.hwnd, win.SW_HIDE)
			return
		case "status", "devices", "config.show", "config.sync", "device.set", "settings.set", "enroll", "pause", "resume", "disconnect", "diagnose", "logs":
		default:
			return
		}
		go s.call(req)
	}
	b.NavigateToString(page)
	b.Resize()
	return true
}
func (s *shell) call(r localapi.Request) {
	ctx, cancel := context.WithTimeout(s.ctx, 5*time.Second)
	defer cancel()
	data, err := localapi.Call(ctx, r)
	if err != nil {
		code := "SERVICE_UNAVAILABLE"
		if err.Error() == "FORBIDDEN" {
			code = "FORBIDDEN"
		}
		data, _ = json.Marshal(map[string]any{"id": r.ID, "error": map[string]string{"code": code}})
	}
	select {
	case s.messages <- data:
		win.PostMessage(s.hwnd, update, 0, 0)
	case <-ctx.Done():
	}
}
func (s *shell) tip(label string) {
	s.icon.SzTip = [128]uint16{}
	text, _ := windows.UTF16FromString(title + " · " + label)
	copy(s.icon.SzTip[:], text)
	win.Shell_NotifyIcon(win.NIM_MODIFY, &s.icon)
}
func (s *shell) open() {
	if !s.ready {
		s.ready = s.browser()
	}
	if !s.ready {
		win.MessageBox(s.hwnd, wide("请通过安装包的“修复”安装 Microsoft Edge WebView2 Runtime，然后重新打开窗口。设备服务仍独立运行。"), wide(title), win.MB_ICONWARNING)
		return
	}
	win.ShowWindow(s.hwnd, win.SW_RESTORE)
	win.SetForegroundWindow(s.hwnd)
	s.Resize()
}
func (s *shell) menu() {
	menu := win.CreatePopupMenu()
	defer win.DestroyMenu(menu)
	for i, label := range []string{"打开设备助手", "立即同步配置", "暂停远控", "退出托盘"} {
		item := win.MENUITEMINFO{FMask: win.MIIM_STRING | win.MIIM_ID, WID: uint32(i + 1), DwTypeData: wide(label)}
		item.CbSize = uint32(unsafe.Sizeof(item))
		win.InsertMenuItem(menu, uint32(i), true, &item)
	}
	var p win.POINT
	win.GetCursorPos(&p)
	win.SetForegroundWindow(s.hwnd)
	switch win.TrackPopupMenu(menu, win.TPM_RETURNCMD|win.TPM_RIGHTBUTTON, p.X, p.Y, 0, s.hwnd, nil) {
	case 1:
		s.open()
	case 2:
		go s.call(localapi.Request{ID: "tray_sync", Op: "config.sync"})
	case 3:
		go s.call(localapi.Request{ID: "tray_pause_status", Op: "status"})
	case 4:
		win.DestroyWindow(s.hwnd)
	}
}
func (s *shell) proc(h win.HWND, msg uint32, w, l uintptr) uintptr {
	switch msg {
	case s.taskbar:
		win.Shell_NotifyIcon(win.NIM_ADD, &s.icon)
	case notify:
		switch l {
		case win.WM_LBUTTONDBLCLK:
			s.open()
		case win.WM_RBUTTONUP:
			s.menu()
		}
	case openWindow:
		s.open()
	case update:
		select {
		case data := <-s.messages:
			var reply struct {
				ID    string
				Error struct{ Code string }
				Data  struct {
					Status
					LocalVersion int64
				}
			}
			json.Unmarshal(data, &reply)
			if reply.ID == "tray_status" {
				if reply.Error.Code == "FORBIDDEN" {
					s.tip("当前账户无访问权限")
				} else {
					s.tip(reply.Data.Label())
				}
			} else if reply.ID == "tray_pause_status" && reply.Data.State != "" {
				go s.call(localapi.Request{ID: "tray_pause", Op: "pause", Version: &reply.Data.LocalVersion})
			} else if s.ready {
				s.Eval("window.agentReply?.(" + string(data) + ")")
			}
		default:
		}
	case win.WM_CLOSE:
		win.ShowWindow(h, win.SW_HIDE)
	case win.WM_SIZE:
		if w == 1 /* SIZE_MINIMIZED */ {
			win.ShowWindow(h, win.SW_HIDE)
		} else if s.ready {
			s.Resize()
		}
	case win.WM_DESTROY:
		win.Shell_NotifyIcon(win.NIM_DELETE, &s.icon)
		win.PostQuitMessage(0)
	default:
		return win.DefWindowProc(h, msg, w, l)
	}
	return 0
}
func Run() error {
	runtime.LockOSThread()
	defer runtime.UnlockOSThread()
	mutex, err := windows.CreateMutex(nil, false, wide(`Local\TtsDeviceAgent.Tray.v1`))
	if mutex != 0 {
		defer windows.CloseHandle(mutex)
	}
	class := wide("TtsDeviceAgentTrayV1")
	if errors.Is(err, windows.ERROR_ALREADY_EXISTS) {
		if h := win.FindWindow(class, nil); h != 0 {
			win.PostMessage(h, openWindow, 0, 0)
		}
		return nil
	}
	if err != nil {
		return err
	}
	win.CoInitializeEx(nil, win.COINIT_APARTMENTTHREADED)
	defer win.CoUninitialize()
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	s := &shell{ctx: ctx, messages: make(chan []byte, 32), taskbar: win.RegisterWindowMessage(wide("TaskbarCreated"))}
	wc := win.WNDCLASSEX{LpfnWndProc: windows.NewCallback(s.proc), HInstance: win.GetModuleHandle(nil), LpszClassName: class, HIcon: win.LoadIcon(0, win.MAKEINTRESOURCE(win.IDI_APPLICATION))}
	wc.CbSize = uint32(unsafe.Sizeof(wc))
	if win.RegisterClassEx(&wc) == 0 {
		return errors.New("TRAY_CLASS")
	}
	s.hwnd = win.CreateWindowEx(0, class, wide(title), win.WS_OVERLAPPEDWINDOW, win.CW_USEDEFAULT, win.CW_USEDEFAULT, 1080, 760, 0, 0, wc.HInstance, nil)
	if s.hwnd == 0 {
		return errors.New("TRAY_WINDOW")
	}
	s.icon = win.NOTIFYICONDATA{HWnd: s.hwnd, UID: 1, CbSize: uint32(unsafe.Sizeof(s.icon)), UFlags: win.NIF_ICON | win.NIF_MESSAGE | win.NIF_TIP, HIcon: wc.HIcon, UCallbackMessage: notify}
	win.Shell_NotifyIcon(win.NIM_ADD, &s.icon)
	go func() {
		for {
			s.call(localapi.Request{ID: "tray_status", Op: "status"})
			select {
			case <-ctx.Done():
				return
			case <-time.After(3 * time.Second):
			}
		}
	}()
	if len(os.Args) < 2 || os.Args[1] != "--background" {
		win.PostMessage(s.hwnd, openWindow, 0, 0)
	}
	var m win.MSG
	for win.GetMessage(&m, 0, 0, 0) > 0 {
		win.TranslateMessage(&m)
		win.DispatchMessage(&m)
	}
	return nil
}
