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
	p.label(page, key+"Label", label, 24, y+5, 146)
	p.add(page, key, "EDIT", "", 176, y, -26, 31, style|win.ES_AUTOHSCROLL)
	p.msg(key, win.EM_SETLIMITTEXT, uintptr(limit), 0)
}
func (p *panel) buildPages() {
	p.button("", "again", "连接 ERP", -150, 60, 126)
	const list = win.LBS_NOTIFY | win.LBS_NOINTEGRALHEIGHT | win.WS_VSCROLL
	p.label("devices", "summary", "", 23, 145, -316)
	p.button("devices", "pause", "暂停本机远控", -298, 136, 144)
	p.button("devices", "edit", "管理设备", -144, 136, 120)
	p.table()
	p.label("devices", "live", "当前远控", 24, -178, -178)
	p.button("devices", "disconnect", "断开所选远控", -172, -188, 150)
	p.add("devices", "sessions", "LISTBOX", "", 22, -144, -22, 88, list)
	p.label("edit", "serial", "", 24, 152, -22)
	p.input("edit", "alias", "本机别名", 204, 32, 0)
	p.add("edit", "managed", "BUTTON", "上报到 ERP", 176, 260, 180, 32, win.BS_AUTOCHECKBOX)
	p.add("edit", "remote", "BUTTON", "允许远控", 382, 260, 210, 32, win.BS_AUTOCHECKBOX)
	p.label("edit", "policy", "", 176, 310, -26)
	p.button("edit", "cancel", "取消", 176, 374, 106)
	p.button("edit", "apply", "保存设备", 296, 374, 146)
	p.label("config", "source", "", 24, 146, -184)
	p.button("config", "sync", "立即同步", -164, 136, 140)
	p.label("config", "period", "", 24, 181, -20)
	p.label("config", "receipt", "", 24, 212, -20)
	p.label("config", "schedule", "", 24, 243, -20)
	p.input("config", "port", "ADB 服务端口", 284, 5, win.ES_NUMBER)
	p.input("config", "directory", "ADB 目录", 328, 512, win.ES_READONLY)
	p.input("config", "wifi", "Wi-Fi 设备", 372, 4096, 0)
	p.label("config", "help", "自动枚举 USB 和已连接设备。内网 IP 用逗号分隔，默认端口 5555。", 176, 406, -22)
	p.input("config", "days", "日志保留天数", 439, 2, win.ES_NUMBER)
	p.button("config", "save", "保存本机设置", 176, 486, 146)
	p.button("config", "discard", "放弃修改", 330, 486, 110)
	p.label("config", "draft", "", 455, 492, -14)
	p.label("updates", "software", "", 24, 150, -22)
	p.label("updates", "progress", "", 24, 195, -22)
	p.label("updates", "checked", "", 24, 240, -22)
	p.button("updates", "checkUpdate", "检查更新", 24, 295, 146)
	p.button("updates", "deferUpdate", "推迟一小时", 185, 295, 146)
	p.label("updates", "hint", "后台自动安装。远控进行中或有未保存的设置时自动等待。", 24, 360, -22)
	p.label("logs", "logTitle", "运行日志", 24, 148, -190)
	p.button("logs", "export", "导出诊断", -172, 138, 150)
	p.add("logs", "events", "EDIT", "", 22, 190, -22, -52, win.ES_READONLY|win.ES_MULTILINE|win.WS_VSCROLL|win.ES_AUTOVSCROLL)
	p.label("pair", "heading", "连接 ERP", 24, 140, -22)
	p.input("pair", "base", "ERP 地址", 185, 512, 0)
	p.put("base", "https://chen.daqiangplatform.com/tts")
	p.input("pair", "token", "ERP API Token", 231, 2048, win.ES_PASSWORD)
	p.input("pair", "machine", "电脑名称", 277, 64, 0)
	p.label("pair", "privacy", "已授权的在线手机将自动上报，绑定店铺后默认允许 ERP 远控。", 176, 332, -22)
	p.button("pair", "register", "连接 ERP", 176, 394, 160)
	p.button("pair", "later", "稍后连接", 350, 394, 128)
	p.send = p.dispatch
}
func (p *panel) navigate(page string) {
	enterPair := page == "pair" && p.page != page
	p.show(page)
	ready := p.online
	p.enable(ready && p.manage, "edit", "save", "sync", "export", "port", "days", "wifi", "register", "machine", "base", "token")
	p.enable(ready && p.manage && len(p.devices) > 0, "edit")
	p.enable(ready && p.manage && p.dirty, "discard")
	p.enable(ready && (!p.state.Paused || p.manage), "pause")
	p.enable(ready && len(p.sessions) > 0, "disconnect")
	if page == "pair" || !ready || !p.manage || !p.state.Register {
		p.fields["again"].ShowWindow(co.SW_HIDE)
	}
	if page == "pair" {
		for _, key := range []string{"devicesTab", "updatesTab", "logsTab", "configTab", "host", "refresh"} {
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
			p.enable(p.manage, "discard")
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
	case "checkUpdate":
		p.ask("update.check", nil, nil)
	case "deferUpdate":
		p.ask("update.defer", nil, nil)
	case "refresh":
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
		p.put("policy", p.state.why())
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
	role := "管理员"
	if !s.CanManage {
		role = "操作员 · 右键托盘可打开管理窗口"
	}
	if s.Register {
		if s.CanManage {
			p.put("state", title+"    /    未连接 ERP")
		} else {
			p.put("state", "未连接 ERP    ·    请右键托盘，以管理员身份打开管理窗口")
		}
	} else {
		p.put("state", title+"    /    "+s.Label()+"    ·    "+role)
	}
	p.put("host", fmt.Sprintf("%s    %s    最近上报 %s    %s", s.Hostname, s.AgentID, clock(s.LastReport), explain(s.LastError)))
	if s.Register {
		p.put("host", s.Hostname)
	}
	p.put("pause", map[bool]string{true: "解除暂停", false: "暂停本机远控"}[s.Paused])
	var rows []string
	count, sel := 0, 0
	for i, d := range p.devices {
		if fingerprint(d.Serial) == p.selected {
			sel = i
		}
		state := map[string]string{"device": "在线", "offline": "离线", "unauthorized": "待手机授权"}[d.ADBState]
		if state == "在线" {
			count++
		}
		if state == "" {
			state = "未知"
		}
		name := d.Serial
		if d.Alias != "" {
			name = d.Alias + " / " + name
		}
		permission := s.why()
		if permission == "" {
			permission = map[bool]string{true: "允许", false: "本机未授权"}[d.RemoteAllowed]
		}
		rows = append(rows, strings.Join([]string{name, state, map[bool]string{true: "已开启", false: "未开启"}[d.Managed], permission}, "\t"))
	}
	p.put("summary", fmt.Sprintf("%d 台在线，共 %d 台     %s", count, len(rows), s.why()))
	if len(rows) == 0 {
		p.put("summary", "未发现设备。请检查 USB 调试授权或添加 Wi-Fi 地址。")
	}
	p.rows(rows, sel)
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
	p.put("source", fmt.Sprintf("%s     当前 v%d / 目标 v%d", p.cfg.Source, s.AppliedVersion, s.TargetVersion))
	p.put("period", fmt.Sprintf("实际状态上报 %d 秒    ·    配置轮询 %d 秒    %s", s.PresenceSeconds, s.PollSeconds, s.why()))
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
