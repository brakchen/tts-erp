package tray

import (
	"fmt"
	"github.com/lxn/win"
	"github.com/rodrigocfd/windigo/co"
	"runtime"
	"strconv"
	"strings"
	"time"
	"unsafe"
)

func (p *panel) msg(k string, m uint32, w, l uintptr) uintptr {
	return win.SendMessage(win.HWND(p.fields[k]), m, w, l)
}
func (p *panel) list(k string, rows []string, selected int) {

	top := p.msg(k, win.LB_GETTOPINDEX, 0, 0)
	p.msg(k, win.LB_RESETCONTENT, 0, 0)
	for _, v := range rows {
		ptr := wide(strings.ReplaceAll(v, "\x00", ""))
		p.msg(k, win.LB_ADDSTRING, 0, uintptr(unsafe.Pointer(ptr)))
		runtime.KeepAlive(ptr)
	}
	if len(rows) > 0 && selected >= 0 {
		p.msg(k, win.LB_SETCURSEL, uintptr(selected), 0)
	}
	if int(top) < len(rows) {
		p.msg(k, win.LB_SETTOPINDEX, top, 0)
	}

	win.InvalidateRect(win.HWND(p.fields[k]), nil, true)
}
func (p *panel) check(k string, b bool) {
	v := uintptr(0)
	if b {
		v = 1
	}
	p.msg(k, win.BM_SETCHECK, v, 0)
}
func (p *panel) checked(k string) bool { return p.msg(k, win.BM_GETCHECK, 0, 0) == 1 }
func (p *panel) enable(ok bool, keys ...string) {
	for _, key := range keys {
		p.fields[key].EnableWindow(ok)
	}
}
func (p *panel) input(page, key, label string, y, limit int, style co.WS) {
	p.label(page, key+"Label", label, 188, y+5, 146)
	p.add(page, key, "EDIT", "", 340, y, -26, 31, style|win.ES_AUTOHSCROLL)
	p.msg(key, win.EM_SETLIMITTEXT, uintptr(limit), 0)
}
func (p *panel) buildPages() {
	p.button("devices", "openERP", "去 ERP 远控", -339, 18, 125)
	p.button("", "again", "连接 ERP", -324, 18, 110)
	const list = win.LBS_NOTIFY | win.LBS_NOINTEGRALHEIGHT | win.WS_VSCROLL
	for _, k := range []string{"scan", "report", "channel"} {
		p.add("devices", k, "STATIC", "", 188, 83, 192, 60, 0)
	}
	p.label("devices", "summary", "正在读取手机列表…", 188, 158, -312)
	p.button("devices", "pause", "暂停本机远控", -286, 153, 139)
	p.button("devices", "edit", "管理设备", -135, 153, 113)
	p.table()
	p.add("devices", "advice", "STATIC", "选中手机查看连接建议", 188, -208, -22, 54, 0)
	p.label("devices", "live", "远控会话", 188, -136, -206)
	p.button("devices", "disconnect", "断开所选会话", -171, -143, 149)
	p.add("devices", "sessions", "LISTBOX", "", 188, -100, -22, 54, list)
	p.label("devices", "empty", "还没有人连接。在 ERP 的「设备绑定」页面选择手机，点击「远程操控」。", 188, -90, -22)
	p.label("edit", "serial", "", 188, 112, -22)
	p.input("edit", "alias", "本机别名", 161, 32, 0)
	p.add("edit", "managed", "BUTTON", "将这台手机上报给 ERP", 340, 221, 350, 30, win.BS_AUTOCHECKBOX)
	p.add("edit", "remote", "BUTTON", "允许从 ERP 远程操作", 340, 267, 350, 30, win.BS_AUTOCHECKBOX)
	p.label("edit", "policy", "", 340, 317, -22)
	p.button("edit", "cancel", "取消", 340, 379, 105)
	p.button("edit", "apply", "保存设备", 459, 379, 125)
	p.label("config", "source", "", 188, 94, -183)
	p.button("config", "sync", "同步策略", -166, 89, 144)
	p.label("config", "period", "", 188, 132, -22)
	p.label("config", "receipt", "", 188, 161, -22)
	p.label("config", "schedule", "", 188, 190, -22)
	p.input("config", "port", "ADB 服务端口", 239, 5, win.ES_NUMBER)
	p.input("config", "directory", "ADB 目录", 281, 512, win.ES_READONLY)
	p.input("config", "wifi", "无线连接地址", 323, 4096, 0)
	p.label("config", "help", "USB 自动识别。无线调试填内网 IP，多个地址用逗号隔开。", 340, 358, -22)
	p.input("config", "days", "日志保留天数", 396, 2, win.ES_NUMBER)
	p.button("config", "save", "保存本机设置", 340, 451, 145)
	p.button("config", "discard", "放弃修改", 496, 451, 114)
	p.label("config", "draft", "", 340, 490, -22)
	p.label("updates", "software", "", 188, 100, -22)
	p.label("updates", "progress", "", 188, 157, -22)
	p.label("updates", "checked", "", 188, 193, -22)
	p.button("updates", "checkUpdate", "检查更新", 188, 245, 145)
	p.button("updates", "deferUpdate", "推迟一小时", 346, 245, 145)
	p.label("updates", "hint", "后台下载并验签，空闲 60 秒后安装。远控或编辑设置期间自动等待。", 188, 307, -22)
	p.label("logs", "logTitle", "最近记录 · 最新在前", 188, 92, -203)
	p.button("logs", "export", "导出诊断文件", -172, 88, 150)
	p.button("logs", "allEvents", "全部", 188, 137, 82)
	p.button("logs", "deviceEvents", "手机连接", 280, 137, 105)
	p.button("logs", "sessionEvents", "远控会话", 395, 137, 105)
	p.button("logs", "serverEvents", "ERP 同步", 510, 137, 105)
	p.add("logs", "events", "EDIT", "", 188, 186, -22, -80, win.ES_READONLY|win.ES_MULTILINE|win.WS_VSCROLL|win.ES_AUTOVSCROLL)
	p.label("logs", "privacyLog", "诊断文件不包含手机画面、输入内容、登录凭据或设备序列号。", 188, -69, -22)
	p.label("pair", "heading", "使用 ERP 管理员或读写权限的 API Token 连接本机。", 188, 111, -22)
	p.input("pair", "base", "ERP 地址", 160, 512, 0)
	p.put("base", "https://chen.daqiangplatform.com/tts")
	p.input("pair", "token", "ERP API Token", 210, 2048, win.ES_PASSWORD)
	p.input("pair", "machine", "电脑名称", 260, 64, 0)
	p.label("pair", "privacy", "只上报已允许的手机。Token 在 3 分钟后自动清空。", 340, 313, -22)
	p.button("pair", "register", "连接 ERP", 340, 367, 136)
	p.button("pair", "later", "稍后连接", 489, 367, 117)
	p.send = p.dispatch
}
func (p *panel) navigate(page string) {
	enterPair := page == "pair" && p.page != page
	p.show(page)
	ready := p.online
	p.enable(ready && p.manage, "sync", "export", "port", "days", "wifi", "register", "machine", "base", "token")
	p.enable(ready && p.manage && p.dirty, "save")
	if !ready || !p.state.DefaultERP || p.state.Register {
		p.fields["openERP"].ShowWindow(co.SW_HIDE)
	}
	p.enable(ready && p.manage && len(p.devices) > 0, "edit")
	p.enable(ready && p.manage && p.dirty, "discard")
	p.enable(ready && (!p.state.Paused || p.manage) && !p.state.Register, "pause")
	p.enable(ready && len(p.sessions) > 0, "disconnect")
	p.enable(ready, "checkUpdate", "deferUpdate")
	p.put("state", map[string]string{"devices": "设备管理", "logs": "诊断日志", "updates": "软件更新", "config": "连接设置", "edit": "管理设备", "pair": "连接 ERP"}[page])
	if page == "pair" || !ready || !p.manage || !p.state.Register {
		p.fields["again"].ShowWindow(co.SW_HIDE)
	}
	if page == "devices" {
		if len(p.sessions) == 0 {
			p.fields["sessions"].ShowWindow(co.SW_HIDE)
		} else {
			p.fields["empty"].ShowWindow(co.SW_HIDE)
		}
	}
	if p.manage || p.adminWindow {
		p.fields["elevate"].ShowWindow(co.SW_HIDE)
	}
	if page == "pair" {
		for _, key := range []string{"devicesTab", "updatesTab", "logsTab", "configTab", "host", "refresh", "elevate"} {
			p.fields[key].ShowWindow(co.SW_HIDE)
		}
		if enterPair {
			p.fields["token"].SetFocus()
		}
	}
	if page == "edit" {
		p.enable(false, "devicesTab", "configTab", "updatesTab", "logsTab", "refresh", "again")
	} else {
		p.enable(true, "refresh", "again")
	}
	p.logFilterButtons()
}
func (p *panel) changed() { p.unsaved = p.dirty || p.page == "edit" || !p.expiry.IsZero() }
func (p *panel) forget() {
	p.expiry = time.Time{}
	p.put("token", "")

	p.changed()
}
func (p *panel) event(k string, code int) {
	if p.rendering {
		return
	}
	if code == win.EN_CHANGE {
		switch k {
		case "token":

			p.expiry = time.Time{}
			if p.text("token") != "" {
				p.expiry = time.Now().Add(3 * time.Minute)
			}
			p.changed()
		case "base":
			p.forget()
		case "port", "wifi", "days":
			p.dirty = true
			p.changed()
			p.put("draft", "尚未保存")
			p.enable(p.manage, "discard", "save")
		}
		return
	}
	if code != 0 {
		return
	}
	if p.op != "" {
		p.note("正在处理，请稍后重试")
		return
	}
	if strings.HasSuffix(k, "Tab") {
		if p.page == "pair" {
			p.forget()
			p.deferred = true
		}
		p.navigate(strings.TrimSuffix(k, "Tab"))
		if p.page == "logs" {
			p.ask("logs", nil, nil)
		}
		return
	}
	switch k {
	case "elevate":
		if !p.manage && !p.adminWindow {
			p.openAdmin()
		}
	case "openERP":
		if p.online && p.state.DefaultERP && !p.state.Register {
			// Open only the trusted product URL. Never pass enrollment data or a serial to the browser.
			if win.ShellExecute(p.hwnd, wide("open"), wide("https://chen.daqiangplatform.com/tts/v2/pages/daily-video-devices"), nil, nil, win.SW_SHOWNORMAL) {
				p.note("已打开设备绑定页，请选择手机并点击「远程操控」。")
			} else {
				p.note("无法打开默认浏览器，请手动进入 ERP 的设备绑定页。")
			}
		}
	case "allEvents", "sessionEvents", "deviceEvents", "serverEvents":
		p.logFilter = k
		p.filterLogs()
	case "checkUpdate":
		p.ask("update.check", nil, nil)
	case "deferUpdate":
		p.ask("update.defer", nil, nil)
	case "refresh":
		p.note("正在读取设备和连接状态…")
		p.manualRefresh = true
		p.start()
	case "again":
		p.deferred = false
		p.navigate("pair")
	case "later":
		p.forget()
		p.deferred = true
		p.navigate("devices")
		p.note("")
	case "register":
		p.register()
	case "pause":
		op := "pause"
		if p.state.Paused {
			op = "resume"
		} else if win.IsWindowVisible(p.hwnd) && !p.confirmPause() {
			return
		}
		p.ask(op, nil, &p.state.LocalVersion)
	case "disconnect":
		i := int(p.msg("sessions", win.LB_GETCURSEL, 0, 0))
		if i >= 0 && i < len(p.sessions) {
			p.ask("disconnect", args{"sid": p.sessions[i].SID}, nil)
		}
	case "edit":
		i := p.deviceIndex()
		if !p.manage || i < 0 || i >= len(p.devices) {
			return
		}
		d := p.devices[i]
		p.editing = d.Serial
		p.editVersion = p.state.LocalVersion
		p.put("serial", "管理设备     "+d.Serial)
		a := d.Alias
		if a == "" {
			r := []rune(d.Serial)
			a = string(r[:min(32, len(r))])
		}
		p.put("alias", a)
		p.check("managed", d.Managed)
		p.check("remote", d.RemoteAllowed)
		reason := p.state.why()
		if reason == "" {
			reason = "关闭上报后，这台手机也将停止接受远控。"
		}
		p.put("policy", reason)
		p.enable(d.Managed && (p.state.PolicyAllowed || d.RemoteAllowed), "remote")
		p.navigate("edit")
		p.changed()
	case "managed":
		p.enable(p.checked("managed") && (p.state.PolicyAllowed || p.checked("remote")), "remote")
	case "cancel":
		p.navigate("devices")
		p.changed()
	case "apply":
		alias := strings.TrimSpace(p.text("alias"))
		if alias == "" {
			p.note("请输入设备别名")
			return
		}
		m := p.checked("managed")
		p.ask("device.set", args{"serial": p.editing, "alias": alias, "managed": m, "remoteAllowed": m && p.checked("remote")}, &p.editVersion)
	case "sync":
		p.ask("config.sync", nil, nil)
	case "export":
		p.ask("diagnose", nil, nil)
	case "discard":
		p.dirty = false
		p.note("已放弃本机设置修改")
		p.changed()
		p.start()
	case "save":
		days, _ := strconv.Atoi(p.text("days"))
		port, _ := strconv.Atoi(p.text("port"))
		if days < 1 || days > 30 || port < 1 || port > 65535 {
			p.note("端口范围 1–65535，日志保留 1–30 天")
			return
		}
		wifi := strings.Fields(strings.NewReplacer(",", " ", "，", " ").Replace(p.text("wifi")))
		a := args{"logDays": days, "wifi": wifi}
		if port != p.cfg.ADBPort {
			a["adbPort"] = port
		}
		p.ask("settings.set", a, &p.cfg.LocalVersion)
	}
}
func (p *panel) register() {
	base := strings.TrimSpace(p.text("base"))
	token := strings.TrimSpace(p.text("token"))
	if token == "" || !strings.HasPrefix(base, "https://") {
		p.note("请核对 HTTPS 地址和 Token")
		return
	}
	name := strings.TrimSpace(p.text("machine"))
	if name == "" {
		p.note("请填写电脑名称")
		return
	}
	a := args{"base": base, "token": token, "displayName": name, "confirm": true}
	p.forget()
	p.ask("enroll", a, &p.state.LocalVersion)
}
func clock(t time.Time) string {
	if t.IsZero() {
		return "暂无"
	}
	return t.Local().Format("2006-01-02 15:04:05")
}
func (p *panel) note(s string) { p.put("feedback", s) }
func (p *panel) render() {
	p.rendering = true
	defer func() { p.rendering = false }()
	s := p.state
	role := "管理模式"
	if !s.CanManage {
		role = "普通模式"
	}
	p.put("role", role)
	p.put("version", "TTS ERP   ·   "+s.ClientVersion)
	host := s.Hostname + "    ·    最近上报 " + shortTime(s.LastReport)
	if !s.CanManage {
		host += "    ·    更改设置请打开管理窗口"
	}
	if s.Register {
		host = "尚未连接 ERP，请通过管理窗口完成连接"
	} else if s.LastError != "" {
		host += "    ·    " + explain(s.LastError)
	} else if s.SyncError != "" {
		host += "    ·    " + s.SyncError
	}
	p.put("host", host)
	p.put("pause", map[bool]string{true: "恢复本机远控", false: "暂停本机远控"}[s.Paused])
	var rows []string
	count, sel, issues := 0, 0, 0
	for i, d := range p.devices {
		if fingerprint(d.Serial) == p.selected {
			sel = i
		}
		link := map[string]string{"device": "在线", "offline": "离线", "unauthorized": "待手机授权"}[d.ADBState]
		if link == "在线" {
			count++
		}
		if link == "" {
			link = "未连接"
		}
		name := d.Serial
		if d.Alias != "" && d.Alias != d.Serial {
			name = d.Alias + " / " + name
		}
		reported := "等待上报"
		switch {
		case !d.Managed:
			reported = "未开启"
		case d.Reported && s.ReportState == "sent":
			reported = "已收到"
		case s.ReportState == "failed":
			reported = "上报失败"
		}
		label := s.phone(d).label
		if label != "已分配给本机" {
			issues++
		}
		for _, item := range p.sessions {
			if item.Serial == d.Serial {
				label = "远控中"
			}
		}
		rows = append(rows, strings.Join([]string{name, link, reported, label}, "\t"))
	}
	p.indicators(count)
	status := "手机列表"
	if issues > 0 {
		status += fmt.Sprintf("   ·   %d 台待确认", issues)
	}
	p.put("summary", status+"     最近扫描 "+shortTime(s.LastScan))
	p.rows(rows, sel)
	p.deviceHelp(sel)
	rows = nil
	sel = 0
	for i, r := range p.sessions {
		if r.SID == p.active {
			sel = i
		}
		rows = append(rows, "远控中     "+r.Serial+"     ·     "+r.Actor)
	}
	p.put("live", fmt.Sprintf("当前远控    %d 路", len(rows)))
	p.list("sessions", rows, sel)
	p.put("software", "当前版本  "+s.ClientVersion+"    ·    内部稳定版")
	p.put("progress", s.UpdateMessage)
	p.put("checked", "上次检查  "+s.LastCheck)
	p.put("source", fmt.Sprintf("ERP 远控策略    本机 v%d / 服务器 v%d", s.AppliedVersion, s.TargetVersion))
	p.put("period", fmt.Sprintf("每 %d 秒上报手机状态    ·    每 %d 秒同步设置    %s", s.PresenceSeconds, s.PollSeconds, s.why()))
	result := ""
	if s.ReceiptResult != "" {
		result = fmt.Sprintf("v%d 已生效", s.ReceiptVersion)
		if s.ReceiptResult != "applied" {
			result = fmt.Sprintf("v%d 已拒绝 %s", s.ReceiptVersion, s.ReceiptReason)
		}
	}
	p.put("receipt", fmt.Sprintf("最近服务器回执 %s    %s    待回执 %d", clock(s.ReceiptAt), result, s.Pending))
	p.put("schedule", "下次同步 "+clock(s.NextSync))
	if !p.dirty {
		p.put("draft", "")
		p.put("port", strconv.Itoa(p.cfg.ADBPort))
		p.put("days", strconv.Itoa(p.cfg.LogDays))
		dir := p.cfg.ADBDirectory
		if dir == "" {
			dir = "安装目录下的 platform-tools"
		}
		p.put("directory", dir)
		p.put("wifi", strings.Join(p.cfg.Wifi, ", "))
	} else if p.cfg.LocalVersion != s.LocalVersion {
		p.put("draft", "版本已变化，请放弃修改后重新核对")
	}
	page := p.page
	if s.CanManage && s.Register && !p.deferred {
		page = "pair"
	} else if page == "pair" {
		p.forget()
		page = "devices"
	}
	if s.CanManage && s.Register && p.page != "pair" && p.text("machine") == "" {
		p.put("machine", s.Hostname)
	}
	p.navigate(page)
}
