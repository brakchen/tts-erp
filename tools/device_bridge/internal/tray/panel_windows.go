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
	dpi        int
	font, bold native.HFONT
	controls   []control
	fields     map[string]native.HWND
	page       string
	err        error
	model
}

func (p *panel) px(n int) int { return n * p.dpi / 96 }
func (p *panel) add(page, key, class, label string, x, y, w, height int, style co.WS) {
	if p.err != nil {
		return
	}
	var ext co.WS_EX
	if class == "EDIT" || class == "LISTBOX" {
		ext = co.WS_EX_CLIENTEDGE
	}
	if class != "STATIC" {
		style |= co.WS_TABSTOP
	} else {
		style |= win.SS_NOPREFIX
	}
	id := len(p.controls) + 100
	h, err := native.CreateWindowEx(ext, native.ClassNameStr(class), label, co.WS_CHILD|style, native.POINT{}, native.SIZE{}, native.HWND(p.hwnd), native.HMENU(id), native.HINSTANCE(win.GetModuleHandle(nil)), 0)
	if err != nil {
		p.err = err
		return
	}
	p.controls = append(p.controls, control{key, page, h, x, y, w, height})
	p.fields[key] = h
	font := p.font
	if key == "state" || key == "heading" {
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
		c.h.MoveWindow(native.POINT{X: int32(x), Y: int32(y)}, native.SIZE{Cx: int32(max(w, 1)), Cy: int32(max(h, 1))}, true)
	}
}
func (p *panel) show(page string) {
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
	}
}
func (p *panel) text(key string) string { v, _ := p.fields[key].GetWindowText(); return v }
func (p *panel) put(key, val string) {
	if p.text(key) != val {
		p.fields[key].SetWindowText(val)
	}
}
func (p *panel) dispose() { p.font.DeleteObject(); p.bold.DeleteObject() }
func newPanel(s *shell, dpi int) (*panel, error) {
	p := &panel{shell: s, dpi: dpi, fields: make(map[string]native.HWND)}
	font := func(size, weight int) (native.HFONT, error) {
		return native.CreateFont(-p.px(size), 0, 0, 0, weight, false, false, false, 1, 0, 0, 5, 0, 0, "Microsoft YaHei UI")
	}
	var err error
	p.font, err = font(15, 400)
	if err != nil {
		return nil, err
	}
	p.bold, err = font(19, 600)
	if err != nil {
		p.font.DeleteObject()
		return nil, err
	}
	p.label("", "state", "正在连接本机服务…", 22, 17, -260)
	p.button("", "refresh", "刷新", -226, 12, 96)
	p.button("", "hide", "收起", -120, 12, 96)
	p.button("", "devicesTab", "设备管理", 22, 60, 122)
	p.button("", "configTab", "参数配置", 152, 60, 122)
	p.button("", "updatesTab", "软件更新", 412, 60, 122)
	p.button("", "logsTab", "运行日志", 282, 60, 122)
	p.label("", "feedback", "", 22, 106, -18)
	p.label("", "host", "", 22, -31, -18)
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
