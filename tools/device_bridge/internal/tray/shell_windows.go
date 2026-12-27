package tray

import (
	"context"

	"encoding/json"
	"errors"
	"github.com/brakchen/tts-erp/tools/device_bridge/internal/localapi"
	"github.com/lxn/win"
	"github.com/rodrigocfd/windigo/co"
	"github.com/rodrigocfd/windigo/ui"

	"github.com/brakchen/tts-erp/tools/device_bridge/internal/updates"
	native "github.com/rodrigocfd/windigo/win"
	"golang.org/x/sys/windows"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"time"
	"unsafe"
)

const title = "TTS ERP · 安卓设备助手"
const notify = win.WM_APP + 1
const update = win.WM_APP + 2
const openWindow = win.WM_APP + 3

func wide(s string) *uint16 { p, _ := windows.UTF16PtrFromString(s); return p }

type shell struct {
	paused              bool
	panel               *panel
	dpi                 int
	hwnd                win.HWND
	icon                win.NOTIFYICONDATA
	taskbar             uint32
	messages            chan []byte
	windowOnly, unsaved bool

	manage, online, adminWindow bool
	ctx                         context.Context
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
	if !s.windowOnly {
		exe, err := os.Executable()
		if err != nil || !win.ShellExecute(s.hwnd, wide("open"), wide(exe), wide("--window"), wide(filepath.Dir(exe)), win.SW_SHOWNORMAL) {
			win.MessageBox(s.hwnd, wide("无法打开设备助手窗口。"), wide(title), win.MB_ICONWARNING)
		}
		return
	}
	if s.panel == nil {
		p, err := newPanel(s, s.dpi)
		if err != nil {
			win.MessageBox(s.hwnd, wide("无法创建原生窗口。请重试或修复安装。"), wide(title), win.MB_ICONWARNING)
			win.DestroyWindow(s.hwnd)
			return
		}
		s.panel = p
		p.restoreSelection()
		r, _ := native.HWND(s.hwnd).GetClientRect()
		p.layout(int(r.Right), int(r.Bottom))
		win.SetTimer(s.hwnd, 1, 1000, 0)
		p.start()
	}
	win.ShowWindow(s.hwnd, win.SW_RESTORE)
	win.SetForegroundWindow(s.hwnd)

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
	if s.paused {
		labels[3] = "打开窗口恢复远控…"
	}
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
		if s.paused {
			if s.manage {
				s.open()
			} else {
				s.openAdmin()
			}
		} else if s.confirmPause() {
			go s.call(localapi.Request{ID: "tray_pause_status", Op: "status"})
		}
	case 4:
		win.DestroyWindow(s.hwnd)
	case 5:
		s.openAdmin()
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
					LocalVersion  int64
					CanManage     bool
					GatewayOnline bool
				}
			}
			json.Unmarshal(data, &reply)
			if reply.ID == "tray_status" {
				s.manage = reply.Data.CanManage
				s.paused = reply.Data.Paused
				s.online = reply.Data.State != ""
				if reply.Error.Code == "FORBIDDEN" {
					s.tip("当前账户无访问权限")
				} else if reply.Data.State == "connected" && !s.paused && !reply.Data.GatewayOnline {
					s.tip("ERP 已连接，远控通道未连接")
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
			} else if s.panel != nil {
				s.panel.reply(data)
			}
		default:
		}
	case win.WM_ERASEBKGND:
		if s.panel != nil {
			s.panel.background(win.HDC(w))
			return 1
		}
		return win.DefWindowProc(h, msg, w, l)
	case win.WM_DRAWITEM:
		if s.panel != nil && l != 0 && s.panel.drawItem((*win.DRAWITEMSTRUCT)(unsafe.Pointer(ui.WmDrawItem{Raw: ui.Wm{LParam: native.LPARAM(l)}}.DrawItemStruct()))) {
			return 1
		}
	case win.WM_NOTIFY:
		if s.panel != nil && w >= 100 && w-100 < uintptr(len(s.panel.controls)) && s.panel.controls[w-100].key == "devices" {
			s.panel.selectionChanged()
		}
	case win.WM_COMMAND:
		if s.panel != nil {
			s.panel.command(w)
		}
	case win.WM_TIMER:
		if s.panel != nil {
			s.panel.tick()
		}
	case win.WM_GETMINMAXINFO:
		if s.windowOnly && s.dpi > 0 {
			info := ui.WmGetMinMaxInfo{Raw: ui.Wm{LParam: native.LPARAM(l)}}.Info()
			info.PtMinTrackSize = native.POINT{X: int32(880 * s.dpi / 96), Y: int32(610 * s.dpi / 96)}
		} else {
			return win.DefWindowProc(h, msg, w, l)
		}
	case win.WM_CLOSE:
		if s.unsaved && win.MessageBox(h, wide("尚有未保存的内容，确定放弃并关闭窗口？"), wide(title), win.MB_YESNO|win.MB_ICONQUESTION|win.MB_DEFBUTTON2) != win.IDYES {
			return 0
		}
		if s.panel != nil {
			s.panel.rememberSelection()
		}
		win.DestroyWindow(h)
	case win.WM_SIZE:
		if w == 1 /* SIZE_MINIMIZED */ {
			return 0
		} else if s.panel != nil {
			s.panel.layout(int(l&65535), int(l>>16))
		}
	case win.WM_DESTROY:
		if s.panel != nil {
			s.panel.dispose()
		}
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
	restart := ""
	defer func() {
		if restart != "" {
			_ = exec.Command(restart, "--background").Start()
		}
	}()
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
	s.dpi = 96
	if windowOnly {
		native.SetProcessDpiAwarenessContext(co.DPI_AWARENESS_CONTEXT_SYSTEM_AWARE)
		s.dpi = max(72, min(native.GetDpiForSystem(), int(win.GetSystemMetrics(win.SM_CXSCREEN))*96/1040, int(win.GetSystemMetrics(win.SM_CYSCREEN)-60)*96/720))
	}
	wc := win.WNDCLASSEX{HbrBackground: win.HBRUSH(win.COLOR_BTNFACE + 1), HCursor: win.LoadCursor(0, win.MAKEINTRESOURCE(win.IDC_ARROW)), LpfnWndProc: windows.NewCallback(s.proc), HInstance: win.GetModuleHandle(nil), LpszClassName: class, HIcon: win.LoadIcon(0, win.MAKEINTRESOURCE(win.IDI_APPLICATION))}
	wc.CbSize = uint32(unsafe.Sizeof(wc))
	if win.RegisterClassEx(&wc) == 0 {
		return errors.New("TRAY_CLASS")
	}
	s.hwnd = win.CreateWindowEx(0, class, wide(title), win.WS_OVERLAPPEDWINDOW|win.WS_CLIPCHILDREN, win.CW_USEDEFAULT, win.CW_USEDEFAULT, int32(1040*s.dpi/96), int32(720*s.dpi/96), 0, 0, wc.HInstance, nil)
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
		if windowOnly && win.IsDialogMessage(s.hwnd, &m) {
			continue
		}
		win.TranslateMessage(&m)
		win.DispatchMessage(&m)
		if !windowOnly && m.Message == update {
			j := updates.Installed()
			self, _ := os.Executable()
			if j.Result == "已更新" && filepath.Dir(self) == j.Previous {
				restart = filepath.Join(j.Target, "tray.exe")
				win.PostMessage(s.hwnd, win.WM_CLOSE, 0, 0)
			}
		}
	}
	return nil
}
func (s *shell) openAdmin() {

	exe, err := os.Executable()
	if err != nil || !win.ShellExecute(s.hwnd, wide("runas"), wide(exe), wide("--manage"), wide(filepath.Dir(exe)), win.SW_SHOWNORMAL) {
		win.MessageBox(s.hwnd, wide("没有打开管理窗口。请确认管理员授权。"), wide(title), win.MB_ICONWARNING)
	}
}

func (s *shell) confirmPause() bool {
	return win.MessageBox(s.hwnd, wide("暂停后，本机所有手机的远控都会断开。恢复时需要打开管理窗口。\n\n确定暂停本机远控吗？"), wide(title), win.MB_YESNO|win.MB_ICONQUESTION|win.MB_DEFBUTTON2) == win.IDYES
}
