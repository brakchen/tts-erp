package tray

import (
	"crypto/sha256"
	"fmt"
	"runtime"
	"strings"
	"unsafe"

	"github.com/lxn/win"
	"golang.org/x/sys/windows/registry"
)

// Keep only a fingerprint for the last selected row, never the serial or API token.
const prefs = `Software\TtsDeviceAgent\Desktop`

func fingerprint(serial string) string { return fmt.Sprintf("%x", sha256.Sum256([]byte(serial))) }
func (p *panel) restoreSelection() {
	key, err := registry.OpenKey(registry.CURRENT_USER, prefs, registry.QUERY_VALUE)
	if err == nil {
		defer key.Close()
		p.selected, _, _ = key.GetStringValue("Selection")
	}
}
func (p *panel) rememberSelection() {
	i := p.deviceIndex()
	if i < 0 || i >= len(p.devices) {
		return
	}
	key, _, err := registry.CreateKey(registry.CURRENT_USER, prefs, registry.SET_VALUE)
	if err == nil {
		defer key.Close()
		key.SetStringValue("Selection", fingerprint(p.devices[i].Serial))
	}
}
func (p *panel) deviceIndex() int {
	return int(int32(p.msg("devices", win.LVM_GETNEXTITEM, ^uintptr(0), win.LVNI_SELECTED)))
}
func (p *panel) table() {
	init := win.INITCOMMONCONTROLSEX{DwICC: win.ICC_LISTVIEW_CLASSES}
	init.DwSize = uint32(unsafe.Sizeof(init))
	win.InitCommonControlsEx(&init)
	p.add("devices", "devices", "SysListView32", "", 188, 198, -22, -218, win.LVS_REPORT|win.LVS_SHOWSELALWAYS|win.LVS_SINGLESEL|win.LVS_NOSORTHEADER)
	if p.err != nil {
		return
	}
	p.msg("devices", win.LVM_SETEXTENDEDLISTVIEWSTYLE, 0, win.LVS_EX_FULLROWSELECT|win.LVS_EX_DOUBLEBUFFER|win.LVS_EX_LABELTIP)
	// The list view owns this empty image list and destroys it with the window.
	images := win.ImageList_Create(1, int32(p.px(34)), win.ILC_COLOR32, 1, 1)
	if images != 0 {
		p.msg("devices", win.LVM_SETIMAGELIST, win.LVSIL_SMALL, uintptr(images))
	}
	p.msg("devices", win.LVM_SETTEXTCOLOR, 0, uintptr(ink))
	for i, name := range []string{"手机 / 序列号", "手机连接", "ERP 上报", "远控状态"} {
		c := win.LVCOLUMN{Mask: win.LVCF_WIDTH | win.LVCF_TEXT, Cx: int32(p.px([]int{318, 140, 110, 208}[i])), PszText: wide(name)}
		p.msg("devices", win.LVM_INSERTCOLUMN, uintptr(i), uintptr(unsafe.Pointer(&c)))
		runtime.KeepAlive(c)
	}
}
func (p *panel) rows(rows []string, sel int) {
	before := int(p.msg("devices", win.LVM_FIRST+4 /* LVM_GETITEMCOUNT */, 0, 0))
	for i, row := range rows {
		for j, text := range strings.SplitN(row, "\t", 4) {
			item := win.LVITEM{Mask: win.LVIF_TEXT, IItem: int32(i), ISubItem: int32(j), PszText: wide(text)}
			cmd := uint32(win.LVM_SETITEM)
			if i >= before && j == 0 {
				cmd = win.LVM_INSERTITEM
			}
			p.msg("devices", cmd, 0, uintptr(unsafe.Pointer(&item)))
			runtime.KeepAlive(item)
		}
	}
	for i := before - 1; i >= len(rows); i-- {
		p.msg("devices", win.LVM_DELETEITEM, uintptr(i), 0)
	}
	if len(rows) > 0 && p.deviceIndex() != sel {
		item := win.LVITEM{State: win.LVIS_SELECTED | win.LVIS_FOCUSED, StateMask: win.LVIS_SELECTED | win.LVIS_FOCUSED}
		p.msg("devices", win.LVM_SETITEMSTATE, uintptr(sel), uintptr(unsafe.Pointer(&item)))
		p.msg("devices", win.LVM_ENSUREVISIBLE, uintptr(sel), 0)
	}
}
func (p *panel) sizeColumns() {
	w := p.contentWidth - p.px(22)
	if w <= 0 {
		return
	}
	for i, v := range []int{w * 34 / 100, w * 19 / 100, w * 18 / 100, w * 29 / 100} {
		p.msg("devices", win.LVM_SETCOLUMNWIDTH, uintptr(i), uintptr(v))
	}
}
func (p *panel) selectionChanged() {
	if p.rendering || p.page != "devices" {
		return
	}
	if i := p.deviceIndex(); i >= 0 && i < len(p.devices) {
		p.selected = fingerprint(p.devices[i].Serial)
		p.deviceHelp(i)
	}
}
