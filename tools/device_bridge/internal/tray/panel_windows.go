package tray

import (
	"github.com/lxn/win"
	"github.com/rodrigocfd/windigo/co"
	native "github.com/rodrigocfd/windigo/win"
	"time"
)

type control struct {
	key, page       string
	h               native.HWND
	x, y, w, height int // negative origins anchor to right/bottom, negative dimensions specify margins
}
type panel struct {
	editPulse time.Time
	*shell
	dpi                       int
	font, bold, medium, glyph native.HFONT
	brushes                   map[win.COLORREF]win.HBRUSH
	lookup                    map[native.HWND]string
	contentWidth              int
	controls                  []control
	fields                    map[string]native.HWND
	page                      string
	err                       error
	model
}

func (p *panel) px(n int) int { return n * p.dpi / 96 }
func (p *panel) add(page, key, class, label string, x, y, w, height int, style co.WS) {
	if p.err != nil {
		return
	}
	var ext co.WS_EX
	if class == "EDIT" || class == "LISTBOX" {
		style |= co.WS_BORDER
	}
	if class != "STATIC" {
		style |= co.WS_TABSTOP
	} else {
		style |= win.SS_NOPREFIX
	}
	if class == "BUTTON" && style == win.WS_TABSTOP {
		style |= win.BS_OWNERDRAW
	}
	if class == "STATIC" {
		style |= win.SS_OWNERDRAW
	}
	id := len(p.controls) + 100
	h, err := native.CreateWindowEx(ext, native.ClassNameStr(class), label, co.WS_CHILD|style, native.POINT{}, native.SIZE{}, native.HWND(p.hwnd), native.HMENU(id), native.HINSTANCE(win.GetModuleHandle(nil)), 0)
	if err != nil {
		p.err = err
		return
	}
	p.controls = append(p.controls, control{key, page, h, x, y, w, height})
	p.fields[key] = h
	p.lookup[h] = key
	font := p.font
	if key == "state" || key == "brand" {
		font = p.bold
	}
	h.SendMessage(co.WM_SETFONT, native.WPARAM(font), 0)
}
func (p *panel) button(page, key, name string, x, y, w int) {
	p.add(page, key, "BUTTON", name, x, y, w, 34, 0)
}
func (p *panel) label(page, key, name string, x, y, w int) {
	p.add(page, key, "STATIC", name, x, y, w, 26, 0)
}
func (p *panel) layout(width, height int) {
	if width <= 0 || height <= 0 {
		return
	}
	p.contentWidth = width - p.px(210)
	unit := p.contentWidth / 3
	for _, c := range p.controls {
		x, y, w, h := p.px(c.x), p.px(c.y), p.px(c.w), p.px(c.height)
		if x < 0 {
			x += width
		}
		if y < 0 {
			y += height
		}
		if w < 0 {
			w += width - x
		}
		if h < 0 {
			h += height - y
		}
		switch c.key {
		case "scan", "report", "channel":
			i := map[string]int{"scan": 0, "report": 1, "channel": 2}[c.key]
			x = p.px(188) + i*unit
			w = unit - p.px(8)
			if i == 2 {
				w = width - x - p.px(22)
			}
		}
		c.h.MoveWindow(native.POINT{X: int32(x), Y: int32(y)}, native.SIZE{Cx: int32(max(w, 1)), Cy: int32(max(h, 1))}, true)
	}
	p.sizeColumns()
}
func (p *panel) show(page string) {
	changed := p.page != page
	p.page = page
	for _, c := range p.controls {
		if c.page == "" || c.page == page {
			c.h.ShowWindow(co.SW_SHOWNA)
		} else {
			c.h.ShowWindow(co.SW_HIDE)
		}
	}
	for _, tab := range []string{"devices", "config", "logs", "updates"} {
		p.fields[tab+"Tab"].EnableWindow(page != tab)
		if changed {
			win.InvalidateRect(win.HWND(p.fields[tab+"Tab"]), nil, false)
		}
	}
}
func (p *panel) text(key string) string { v, _ := p.fields[key].GetWindowText(); return v }
func (p *panel) put(key, val string) {
	if p.text(key) != val {
		p.fields[key].SetWindowText(val)
		win.InvalidateRect(win.HWND(p.fields[key]), nil, false)
	}
}
func (p *panel) dispose() {
	for _, f := range []native.HFONT{p.font, p.bold, p.medium, p.glyph} {
		if f != 0 {
			f.DeleteObject()
		}
	}
	for _, b := range p.brushes {
		win.DeleteObject(win.HGDIOBJ(b))
	}
}
func newPanel(s *shell, dpi int) (*panel, error) {
	p := &panel{shell: s, dpi: dpi, fields: make(map[string]native.HWND), lookup: map[native.HWND]string{}, brushes: map[win.COLORREF]win.HBRUSH{}}
	font := func(size, weight int) (native.HFONT, error) {
		return native.CreateFont(-p.px(size), 0, 0, 0, weight, false, false, false, 1, 0, 0, 5, 0, 0, "Microsoft YaHei UI")
	}
	var err error
	p.font, err = font(14, 400)
	if err != nil {
		return nil, err
	}
	p.bold, err = font(21, 650)
	if err != nil {
		p.font.DeleteObject()
		return nil, err
	}
	p.medium, err = font(15, 600)
	if err != nil {
		p.dispose()
		return nil, err
	}
	p.glyph, err = native.CreateFont(-p.px(17), 0, 0, 0, 400, false, false, false, 1, 0, 0, 5, 0, 0, "Segoe MDL2 Assets")
	if err != nil {
		p.dispose()
		return nil, err
	}
	p.label("", "brand", "设备助手", 21, 22, 130)
	p.label("", "version", "TTS ERP", 22, 53, 136)
	for i, item := range []struct{ key, name string }{{"devices", "设备管理"}, {"logs", "诊断日志"}, {"config", "连接设置"}, {"updates", "软件更新"}} {
		p.add("", item.key+"Tab", "BUTTON", item.name, 12, 105+49*i, 140, 41, 0)
	}
	p.label("", "role", "普通模式", 23, -100, 127)
	p.button("", "elevate", "打开管理窗口", 12, -65, 140)
	p.add("", "state", "STATIC", "正在读取本机状态…", 188, 15, -230, 33, 0)
	p.button("", "refresh", "刷新", -202, 18, 85)
	p.button("", "hide", "收起", -107, 18, 85)
	p.label("", "host", "", 188, 49, -22)
	p.label("", "feedback", "", 188, -33, -18)
	p.buildPages()
	if p.err != nil {
		p.dispose()
		return nil, p.err
	}
	p.navigate("devices")
	return p, nil
}
func (p *panel) command(w uintptr) {
	idx := int(w&0xffff) - 100
	if idx < 0 || idx >= len(p.controls) {
		return
	}
	key := p.controls[idx].key
	if key == "hide" && w>>16 == 0 {
		win.PostMessage(p.hwnd, win.WM_CLOSE, 0, 0)
		return
	}
	p.event(key, int(w>>16))
}
