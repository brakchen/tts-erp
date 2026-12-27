package tray

import (
	"github.com/lxn/win"
	native "github.com/rodrigocfd/windigo/win"
	"strings"
)

// Keep the native buttons, lists, edit controls and keyboard focus behavior.
// Only the presentation of labels and push buttons is owner-drawn.
var (
	paper       = win.RGB(255, 255, 255)
	ink         = win.RGB(22, 43, 55)
	muted       = win.RGB(83, 103, 118)
	soft        = win.RGB(240, 245, 249)
	sidebar     = win.RGB(19, 42, 56)
	selectedTab = win.RGB(32, 77, 86)
	ice         = win.RGB(187, 211, 220)
	mint        = win.RGB(132, 230, 205)
	jade        = win.RGB(0, 111, 93)
	wash        = win.RGB(229, 247, 241)
	amber       = win.RGB(141, 73, 11)
	warning     = win.RGB(255, 244, 225)
)

func (p *panel) brush(c win.COLORREF) win.HBRUSH {
	if b := p.brushes[c]; b != 0 {
		return b
	}
	b := win.CreateBrushIndirect(&win.LOGBRUSH{LbColor: c})
	if b != 0 {
		p.brushes[c] = b
	}
	return b
}
func (p *panel) box(dc win.HDC, r win.RECT, c win.COLORREF) {
	region := win.CreateRectRgn(r.Left, r.Top, r.Right, r.Bottom)
	if region != 0 {
		win.FillRgn(dc, region, p.brush(c))
		win.DeleteObject(win.HGDIOBJ(region))
	}
}
func (p *panel) background(dc win.HDC) {
	var r win.RECT
	win.GetClientRect(p.hwnd, &r)
	p.box(dc, r, paper)
	r.Right = int32(p.px(164))
	p.box(dc, r, sidebar)
}
func paintText(dc win.HDC, r win.RECT, value string, font native.HFONT, color win.COLORREF, flags uint32) {
	old := win.SelectObject(dc, win.HGDIOBJ(font))
	prev := win.SetTextColor(dc, color)
	mode := win.SetBkMode(dc, win.TRANSPARENT)
	win.DrawTextEx(dc, wide(value), -1, &r, flags|win.DT_NOPREFIX|win.DT_END_ELLIPSIS, nil)
	win.SetBkMode(dc, mode)
	win.SetTextColor(dc, prev)
	win.SelectObject(dc, old)
}

const odtButton = 4
const odtStatic = 5
const lineFlags = win.DT_SINGLELINE | win.DT_VCENTER

var icons = map[string]string{
	"devicesTab": "\ue8ea", "configTab": "\ue713", "updatesTab": "\ue895", "logsTab": "\ue9d9",
}

func (p *panel) drawItem(di *win.DRAWITEMSTRUCT) bool {
	key, ok := p.lookup[native.HWND(di.HwndItem)]
	if !ok || (di.CtlType != odtButton && di.CtlType != odtStatic) {
		return false
	}
	dc, r := di.HDC, di.RcItem
	txt := p.text(key)
	font, fg, bg := p.font, ink, paper
	step := func(n int) int32 { return int32(p.px(n)) }
	if di.CtlType == odtButton {
		disabled := !win.IsWindowEnabled(di.HwndItem)
		bg = soft
		icon, nav := icons[key]
		if nav || key == "elevate" {
			fg, bg = ice, sidebar
			if nav && strings.TrimSuffix(key, "Tab") == p.page {
				fg, bg = paper, selectedTab
			}
			if key == "elevate" {
				fg, bg = mint, selectedTab
			}
		} else if disabled {
			fg, bg = win.RGB(130, 144, 154), win.RGB(243, 246, 248)
		} else {
			switch key {
			case "apply", "register", "save", "checkUpdate", "sync", "edit", "export", "again", "openERP":
				fg, bg = paper, jade
			case "pause", "disconnect":
				fg, bg = amber, warning
			}
		}
		if di.ItemState&win.ODS_SELECTED != 0 {
			fg, bg = paper, selectedTab
		}
		p.box(dc, r, bg)
		if nav {
			if strings.TrimSuffix(key, "Tab") == p.page {
				mark := r
				mark.Right = step(3)
				p.box(dc, mark, mint)
				font = p.medium
			}
			r.Left += step(14)
			paintText(dc, r, icon, p.glyph, fg, lineFlags)
			r.Left += step(30)
			paintText(dc, r, txt, font, fg, lineFlags)
		} else {
			paintText(dc, r, txt, font, fg, lineFlags|win.DT_CENTER)
		}
		if di.ItemState&win.ODS_FOCUS != 0 {
			f := di.RcItem
			f.Left += 3
			f.Right -= 3
			f.Top += 3
			f.Bottom -= 3
			win.DrawFocusRect(dc, &f)
		}
		return true
	}
	switch key {
	case "brand":
		bg, fg, font = sidebar, paper, p.bold
	case "version":
		bg, fg = sidebar, mint
	case "role":
		bg, fg = sidebar, ice
	case "state":
		font = p.bold
	case "serial", "software", "logTitle", "summary", "live", "source", "heading":
		font = p.medium
	case "feedback":
		fg = jade
	case "scan", "report", "channel":
		bg, fg = p.statusColor(key)
		p.box(dc, r, bg)
		first, second, _ := strings.Cut(txt, "\n")
		r.Left += step(13)
		r.Right -= step(6)
		cap := r
		cap.Top = step(5)
		cap.Bottom = step(28)
		paintText(dc, cap, first, p.font, fg, lineFlags)
		r.Top = step(26)
		r.Bottom -= step(4)
		paintText(dc, r, second, p.medium, fg, lineFlags)
		return true
	case "advice":
		bg = soft
		p.box(dc, r, bg)
		r.Left += step(13)
		r.Right -= step(10)
		r.Top += step(7)
		paintText(dc, r, txt, p.font, ink, win.DT_WORDBREAK)
		return true
	default:
		fg = muted
	}
	p.box(dc, r, bg)
	paintText(dc, r, txt, font, fg, lineFlags)
	return true
}
