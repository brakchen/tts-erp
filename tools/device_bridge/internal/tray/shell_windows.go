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
	hwnd                        win.HWND
	icon                        win.NOTIFYICONDATA
	taskbar                     uint32
	messages                    chan []byte
	windowOnly, unsaved         bool
	ready                       bool
	manage, online, adminWindow bool
	ctx                         context.Context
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
	if s.adminWindow {
		b.DataPath += "Management"
	}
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
		case "dirty", "clean":
			s.unsaved = req.Op == "dirty"
			return
		case "hide":
			win.PostMessage(s.hwnd, win.WM_CLOSE, 0, 0)
			return
		case "status", "devices", "config.show", "config.sync", "device.set", "settings.set", "enroll.shops", "enroll", "pause", "resume", "disconnect", "diagnose", "logs":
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
	// Keep the notification icon entirely native; the window owns WebView2's lifetime.
	if !s.windowOnly {
		exe, err := os.Executable()
		if err != nil || !win.ShellExecute(s.hwnd, wide("open"), wide(exe), wide("--window"), wide(filepath.Dir(exe)), win.SW_SHOWNORMAL) {
			win.MessageBox(s.hwnd, wide("无法打开设备助手窗口。"), wide(title), win.MB_ICONWARNING)
		}
		return
	}
	if !s.ready {
		s.ready = s.browser()
	}
	if !s.ready {
		win.MessageBox(s.hwnd, wide("窗口初始化失败。请检查 Microsoft Edge WebView2 Runtime 和用户缓存目录后重试。设备服务仍独立运行。"), wide(title), win.MB_ICONWARNING)
		win.DestroyWindow(s.hwnd)
		return
	}
	win.ShowWindow(s.hwnd, win.SW_RESTORE)
	win.SetForegroundWindow(s.hwnd)
	s.Resize()
}
func trayCommands(manage, online bool) []uint32 {
	ids := []uint32{1}
	if manage {
		ids = append(ids, 2)
	} else {
		ids = append(ids, 5)
	}
	if online {
		ids = append(ids, 3)
	}
	return append(ids, 4)
}
func (s *shell) menu() {
	menu := win.CreatePopupMenu()
	defer win.DestroyMenu(menu)
	labels := []string{"", "打开设备助手", "立即同步配置", "暂停远控", "退出托盘", "以管理员身份打开管理窗口…"}
	for i, id := range trayCommands(s.manage, s.online) {
		item := win.MENUITEMINFO{FMask: win.MIIM_STRING | win.MIIM_ID, WID: id, DwTypeData: wide(labels[id])}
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
	case 5:
		exe, err := os.Executable()
		if err != nil || !win.ShellExecute(s.hwnd, wide("runas"), wide(exe), wide("--manage"), wide(filepath.Dir(exe)), win.SW_SHOWNORMAL) {
			win.MessageBox(s.hwnd, wide("没有打开管理窗口。请确认管理员授权。"), wide(title), win.MB_ICONWARNING)
		}
	}
}
func (s *shell) proc(h win.HWND, msg uint32, w, l uintptr) uintptr {
	switch msg {
	case s.taskbar:
		if s.windowOnly {
			return 0
		}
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
					CanManage    bool
				}
			}
			json.Unmarshal(data, &reply)
			if reply.ID == "tray_status" {
				s.manage = reply.Data.CanManage
				s.online = reply.Data.State != ""
				if reply.Error.Code == "FORBIDDEN" {
					s.tip("当前账户无访问权限")
				} else {
					s.tip(reply.Data.Label())
				}
			} else if reply.ID == "tray_pause_status" && reply.Data.State != "" {
				go s.call(localapi.Request{ID: "tray_pause", Op: "pause", Version: &reply.Data.LocalVersion})
			} else if reply.ID == "tray_pause_status" || reply.ID == "tray_pause" || reply.ID == "tray_sync" {
				msg := "远控已暂停。"
				if reply.ID == "tray_sync" {
					msg = "配置同步已排队。"
				}
				if reply.Error.Code != "" || reply.ID == "tray_pause_status" {
					msg = "操作未确认，请打开设备助手核对状态。"
				}
				if reply.Error.Code == "PAUSE_NOT_SAVED" {
					msg = "当前已暂停，但未能保存。请在重启前重试。"
				}
				win.MessageBox(s.hwnd, wide(msg), wide(title), win.MB_OK)
			} else if s.ready {
				s.Eval("window.agentReply?.(" + string(data) + ")")
			}
		default:
		}
	case win.WM_CLOSE:
		if s.unsaved && win.MessageBox(h, wide("尚有未保存的内容，确定放弃并关闭窗口？"), wide(title), win.MB_YESNO|win.MB_ICONQUESTION|win.MB_DEFBUTTON2) != win.IDYES {
			return 0
		}
		win.DestroyWindow(h)
	case win.WM_SIZE:
		if w == 1 /* SIZE_MINIMIZED */ {
			return 0
		} else if s.ready {
			s.Resize()
		}
	case win.WM_DESTROY:
		if !s.windowOnly {
			win.Shell_NotifyIcon(win.NIM_DELETE, &s.icon)
		}
		win.PostQuitMessage(0)
	default:
		return win.DefWindowProc(h, msg, w, l)
	}
	return 0
}
func Run() error {
	runtime.LockOSThread()
	defer runtime.UnlockOSThread()
	adminWindow := len(os.Args) == 2 && os.Args[1] == "--manage"
	windowOnly := adminWindow || len(os.Args) == 2 && os.Args[1] == "--window"
	suffix := ""
	if windowOnly {
		suffix = ".Window"
	}
	if adminWindow {
		if !windows.GetCurrentProcessToken().IsElevated() {
			return errors.New("ADMIN_REQUIRED")
		}
		suffix = ".Management"
	}
	mutex, err := windows.CreateMutex(nil, false, wide("Local\\TtsDeviceAgent.Tray.v1"+suffix))
	if mutex != 0 {
		defer windows.CloseHandle(mutex)
	}
	class := wide("TtsDeviceAgentTrayV1" + suffix)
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
	s := &shell{windowOnly: windowOnly, adminWindow: adminWindow, ctx: ctx, messages: make(chan []byte, 32), taskbar: win.RegisterWindowMessage(wide("TaskbarCreated"))}
	wc := win.WNDCLASSEX{LpfnWndProc: windows.NewCallback(s.proc), HInstance: win.GetModuleHandle(nil), LpszClassName: class, HIcon: win.LoadIcon(0, win.MAKEINTRESOURCE(win.IDI_APPLICATION))}
	wc.CbSize = uint32(unsafe.Sizeof(wc))
	if win.RegisterClassEx(&wc) == 0 {
		return errors.New("TRAY_CLASS")
	}
	s.hwnd = win.CreateWindowEx(0, class, wide(title), win.WS_OVERLAPPEDWINDOW, win.CW_USEDEFAULT, win.CW_USEDEFAULT, 1080, 760, 0, 0, wc.HInstance, nil)
	if s.hwnd == 0 {
		return errors.New("TRAY_WINDOW")
	}
	if !windowOnly {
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
	}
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
