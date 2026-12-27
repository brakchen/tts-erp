package tray

import (
	"context"
	"encoding/json"
	"github.com/brakchen/tts-erp/tools/device_bridge/internal/localapi"
	"github.com/lxn/win"
	"strconv"
	"time"
)

type args map[string]any
type session struct{ SID, Serial, Actor string }
type device struct {
	Reported                bool
	RouteState              string
	Serial, Alias, ADBState string
	Managed, RemoteAllowed  bool
}
type state struct {
	DefaultERP                         bool
	GatewayOnline                      bool
	ScanState, ScanReason, ReportState string
	LastScan                           time.Time
	ReportedCount                      int
	Status
	Verified, CanManage, Register, PolicyAllowed                                          bool
	Sessions                                                                              []session
	SessionDevice, ActorLabel, Hostname, AgentID, LastError, ReceiptReason, ReceiptResult string
	LastReport, ReceiptAt, NextSync                                                       time.Time
	AppliedVersion, TargetVersion, ReceiptVersion, LocalVersion                           int64
	PresenceSeconds, PollSeconds, Pending                                                 int
}

func (s state) why() string {
	if !s.PolicyAllowed {
		if s.State == "retrying" {
			if s.SyncError != "" {
				return s.SyncError
			}
			if s.LastError != "" {
				return explain(s.LastError)
			}
			return "正在连接 ERP"
		}
		if s.Pending > 0 {
			return "等待配置回执"
		}
		if !s.Verified {
			return "等待策略确认"
		}
		return "服务器未开启远控"
	}
	if s.Paused {
		return "本机已暂停"
	}
	return ""
}

type config struct {
	LocalVersion         int64
	Source, ADBDirectory string
	ADBPort, LogDays     int
	Wifi                 []string
}
type model struct {
	lines                              []string
	logFilter                          string
	manualRefresh                      bool
	state, next                        state
	cfg                                config
	devices, incoming                  []device
	sessions                           []session
	seq                                int
	expiry, nextPoll, deadline         time.Time
	dirty, rendering, deferred         bool
	editing, selected, active, op, rid string
	editVersion                        int64
	send                               func(localapi.Request)
}

func (p *panel) dispatch(r localapi.Request) { go p.call(r) }
func (p *panel) ask(op string, a args, v *int64) {
	p.seq++
	p.rid = "ui_" + strconv.Itoa(p.seq)
	p.op = op
	p.deadline = time.Now().Add(6500 * time.Millisecond)
	if a == nil {
		a = args{}
	}
	data, _ := json.Marshal(a)
	switch op {
	case "status", "devices", "config.show", "logs":
	case "enroll":
		p.enable(false, "register", "base", "token", "machine", "later")
		p.note("正在连接 ERP…")
	case "settings.set":
		p.enable(false, "port", "days", "wifi")
		p.note("正在保存…")
	case "device.set":
		p.enable(false, "alias", "remote", "managed", "apply")
		p.note("正在保存…")
	default:
		p.note("正在处理…")
	}
	p.send(localapi.Request{ID: p.rid, Op: op, Args: data, Version: v})
}
func (p *panel) start() {
	if p.op != "" || p.page == "edit" {
		return
	}
	p.next = state{}
	p.nextPoll = time.Now().Add(5 * time.Second)
	p.ask("status", nil, nil)
}
func (p *panel) tick() {
	if p.unsaved && time.Since(p.editPulse) > 3*time.Second {
		p.editPulse = time.Now()
		go localapi.Call(context.Background(), localapi.Request{ID: "draft", Op: "update.editing"})
	}
	now := time.Now()
	if !p.expiry.IsZero() && !now.Before(p.expiry) {
		p.forget()
		p.note("已清除临时 Token，请重新输入")
	}
	if p.op != "" && now.After(p.deadline) {
		p.fail("TIMEOUT")
		return
	}
	if now.After(p.nextPoll) {
		p.start()
	}
}
func (p *panel) fail(code string) {
	op := p.op
	p.op = ""
	switch op {
	case "status", "devices", "config.show":
		p.online = false
		p.manualRefresh = false
		p.manage = false
		p.forget()
		p.navigate(p.page)
		p.put("state", "本机服务未连接")
		p.put("host", "请检查 Windows 服务 TtsDeviceAgent，然后点击刷新")
		p.devices = nil
		p.sessions = nil
		p.rows(nil, -1)
		p.list("sessions", nil, -1)
		p.put("summary", "等待服务恢复")
		p.put("live", "无法读取远控会话")
		p.put("empty", "")
		for _, key := range []string{"scan", "report", "channel"} {
			p.put(key, "服务未连接\n状态未知")
		}
		p.deviceHelp(-1)
		if code == "FORBIDDEN" {
			p.note("当前账户无权访问设备服务。请右键托盘打开管理窗口，或联系管理员授权 TtsDeviceAgentUsers 组。")
			return
		}
	case "enroll":
		p.enable(p.manage, "register", "base", "token", "machine", "later")
	case "settings.set":
		p.enable(p.manage, "port", "wifi", "days")
	case "device.set":
		p.enable(true, "alias", "managed", "apply")
		p.enable(p.checked("managed") && (p.state.PolicyAllowed || p.checked("remote")), "remote")
	}
	p.note(explain(code))
}
func (p *panel) reply(raw []byte) {
	var r struct {
		ID    string
		Error struct{ Code string }
		Data  json.RawMessage
	}
	if json.Unmarshal(raw, &r) != nil || p.op == "" || r.ID != p.rid {
		return
	}
	if r.Error.Code != "" {
		p.fail(r.Error.Code)
		return
	}
	decode := func(dst any) bool {
		if json.Unmarshal(r.Data, dst) != nil {
			p.fail("INVALID_RESPONSE")
			return false
		}
		return true
	}
	switch p.op {
	case "status":
		if !decode(&p.next) {
			return
		}
		p.ask("devices", nil, nil)
		return
	case "devices":
		var d struct {
			LocalVersion int64
			Items        []device
		}
		if !decode(&d) {
			return
		}
		if p.next.LocalVersion != d.LocalVersion {
			p.fail("LOCAL_VERSION_CONFLICT")
			return
		}
		p.incoming = d.Items
		p.ask("config.show", nil, nil)
		return
	case "config.show":
		var c config
		if !decode(&c) {
			return
		}
		if p.next.LocalVersion != c.LocalVersion {
			p.fail("LOCAL_VERSION_CONFLICT")
			return
		}
		if i := p.deviceIndex(); i >= 0 && i < len(p.devices) {
			p.selected = fingerprint(p.devices[i].Serial)
		}
		if i := int(p.msg("sessions", win.LB_GETCURSEL, 0, 0)); i >= 0 && i < len(p.sessions) {
			p.active = p.sessions[i].SID
		}
		if !p.online {
			p.note("")
		}
		p.state = p.next
		p.devices = p.incoming
		p.sessions = p.state.Sessions
		s := p.state
		if s.ActiveSession != "" {
			found := false
			for _, item := range p.sessions {
				if item.SID == s.ActiveSession {
					found = true
				}
			}
			if !found {
				p.sessions = append(p.sessions, session{s.ActiveSession, s.SessionDevice, s.ActorLabel})
			}
		}
		if !p.dirty {
			p.cfg = c
		}
		p.online = true
		p.manage = s.CanManage
		p.render()
		p.put("empty", "还没有人连接。在 ERP 的「设备绑定」页面选择手机，点击「远程操控」。")
		if p.manualRefresh {
			p.manualRefresh = false
			p.note("已刷新  " + time.Now().Format("15:04:05"))
		}
		if p.page == "logs" {
			p.ask("logs", nil, nil)
			return
		}
	case "update.check":
		p.note("已请求检查更新")
	case "update.defer":
		p.note("已请求推迟一小时")
	case "logs":
		var lines []string
		if !decode(&lines) {
			return
		}
		p.lines = lines
		p.filterLogs()
	default:
		var result struct {
			File   string
			Queued bool
		}
		if !decode(&result) {
			return
		}
		p.note("操作成功")
		switch p.op {
		case "diagnose":
			p.note("已导出至 " + result.File)
		case "config.sync":
			p.note("同步已排队，请查看服务器回执")
		case "pause":
			p.note("已暂停本机所有手机的远控，恢复时请使用管理窗口")
		case "resume":
			p.note("已恢复本机远控")
		case "disconnect":
			p.note("已发出断开请求，请核对会话列表")
		case "settings.set":
			p.note("本机设置已保存")
			p.dirty = false
			p.changed()
		case "device.set":
			p.enable(true, "alias", "managed", "apply")
			p.navigate("devices")
			p.changed()
		case "enroll":
			p.enable(true, "later")
			p.note("已连接 ERP，正在同步配置")
		}
		p.op = ""
		p.start()
		return
	}
	p.op = ""
}
func explain(code string) string {
	labels := map[string]string{
		"ERP_NETWORK":       "连接 ERP 失败",
		"TLS_CERT_OR_CLOCK": "证书或系统时间异常",
		"CHECK_CLOCK":       "本机时间偏差过大",
		"INVALID_RESPONSE":  "服务器响应异常",
		"STALE_EPOCH":       "启动代次已失效，请检查重复实例后重启服务", "ERP_HTTP_404": "接口不存在，请核对 ERP 地址和服务部署", "INVALID_TOKEN_INPUT": "请核对 ERP 地址和 Token",
		"ERP_TOKEN_INVALID":        "Token 已失效或填写错误",
		"READWRITE_TOKEN_REQUIRED": "需要具有读写或管理员权限的 ERP API Token",
		"REGISTRATION_UNAVAILABLE": "未找到连接接口，请检查 ERP 地址或更新服务端",
		"REGISTRATION_CONFLICT":    "本机注册记录冲突，请核对 ERP 主机记录",
		"SHOP_DENIED":              "此 Token 没有可用店铺，请在 ERP 后台检查权限",
		"ERP_RATE_LIMIT":           "请求频繁，请稍后重试",
		"PAUSE_NOT_SAVED":          "当前已暂停，保存失败，请在重启前重试。",
		"FORBIDDEN":                "权限不足，请联系管理员",
		"LOCAL_VERSION_CONFLICT":   "设置已被修改，请刷新后重试",
		"NOT_CONNECTED":            "未连接服务器，无法同步",
		"POLICY_DISABLED":          "服务器策略未放行远控",
		"DEVICE_BUSY":              "请先断开远控",
		"INVALID_REQUEST":          "请核对输入内容和可信 ADB 目录",
		"ADB_UNAVAILABLE":          "ADB 服务不可用",
		"SERVICE_UNAVAILABLE":      "本机服务离线，请检查服务并刷新",
		"TIMEOUT":                  "操作超时，请刷新核实结果",
	}
	if text := labels[code]; text != "" {
		return text
	}
	return code
}
