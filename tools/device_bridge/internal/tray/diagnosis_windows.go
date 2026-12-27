package tray

import (
	"fmt"
	"github.com/lxn/win"
	"strings"
	"time"
)

type lineStatus struct{ label, advice string }

func (s state) phone(d device) lineStatus {
	switch {
	case s.ScanState == "error":
		return lineStatus{"等待扫描", "ADB 扫描失败，上次列表可能已过期。请检查连接设置中的 ADB 端口。"}
	case d.ADBState == "unauthorized":
		return lineStatus{"待手机授权", "请解锁手机，在手机上确认允许这台电脑进行 USB 调试。"}
	case d.ADBState != "device":
		return lineStatus{"手机未连接", "检查手机供电、数据线和 USB 调试。无线设备请核对地址。"}
	case !d.Managed:
		return lineStatus{"未开启上报", "请在管理窗口选中此手机，进入「管理设备」开启上报。"}
	case !d.RemoteAllowed:
		return lineStatus{"本机未允许", "管理窗口 → 管理设备 → 允许从 ERP 远程操作。"}
	case s.Register:
		return lineStatus{"未连接 ERP", "请在管理窗口连接 ERP，手机才能上报。"}
	case s.Paused:
		return lineStatus{"已暂停", "本机已暂停所有手机的远控。请在管理窗口恢复远控。"}
	case s.why() != "":
		return lineStatus{"策略未就绪", s.why() + "。在「连接设置」查看同步回执。"}
	case !s.GatewayOnline:
		return lineStatus{"通道未连接", "ERP 同步正常不代表视频通道正常。请检查网络、代理和防火墙是否允许 WSS。"}
	case s.ReportState == "failed":
		return lineStatus{"上报失败", "请检查网络和 ERP 连接，助手会自动重试。"}
	case !d.Reported || s.ReportState != "sent":
		return lineStatus{"等待回执", "尚未收到 ERP 对本轮扫描的确认。请稍候，在「诊断日志」查看上报结果。"}
	}
	switch d.RouteState {
	case "active":
		return lineStatus{"已分配给本机", "可从 ERP → 设备绑定 → 远程操控发起连接。实际可用性还取决于占用和操作权限。"}
	case "disabled":
		return lineStatus{"绑定已停用", "请在 ERP 的设备绑定页确认手机的绑定是否启用。"}
	case "other_host":
		return lineStatus{"归属其他主机", "请在 ERP 客户机详情核对归属，不要同时连接到多台主机。"}
	case "legacy":
		return lineStatus{"仍由旧桥接管理", "请在 ERP 客户机详情检查归属，确认是否需要移机。"}
	case "conflict":
		return lineStatus{"主机归属冲突", "多台主机上报同一设备。请先确认实际连接，再到 ERP 修复归属。"}
	case "pending":
		return lineStatus{"等待分配", "已上报，等待 ERP 确认设备归属。若持续等待，请检查客户机详情。"}
	case "unconfirmed":
		return lineStatus{"检查店铺授权", "已上报，ERP 未确认归属。请核对设备绑定，再到 ERP → 客户机 → 查看详情检查店铺授权。"}
	}
	return lineStatus{"归属未确认", "ERP 未返回设备归属，请在设备绑定页检查能否远控。"}
}
func (p *panel) deviceHelp(i int) {
	text := "没找到手机？请连接数据线，开启 USB 调试并在手机上确认授权。"
	if !p.online {
		text = "无法读取本机服务。检查 Windows 服务 TtsDeviceAgent 是否正在运行，然后刷新。"
	} else if p.state.ScanState == "error" {
		text = "ADB 扫描未完成，请检查连接设置中的端口或查看诊断日志。"
	} else if i >= 0 && i < len(p.devices) {
		d := p.devices[i]
		text = d.Serial + "   ·   " + p.state.phone(d).advice
	}
	p.put("advice", text)
}
func (p *panel) statusColor(k string) (win.COLORREF, win.COLORREF) {
	s := p.state
	good := false
	if p.online {
		switch k {
		case "scan":
			good = s.ScanState == "ok"
		case "report":
			good = s.ReportState == "sent" && s.State == "connected" && !p.unconfirmed()
		case "channel":
			good = s.GatewayOnline && !s.Paused && s.PolicyAllowed
		}
	}
	if good {
		return wash, jade
	}
	return warning, amber
}
func (p *panel) unconfirmed() bool {
	for _, d := range p.devices {
		if d.Reported && d.RouteState != "active" {
			return true
		}
	}
	return false
}
func shortTime(t time.Time) string {
	if t.IsZero() {
		return "暂无"
	}
	return t.Local().Format("15:04:05")
}
func (p *panel) indicators(count int) {
	s := p.state
	scan := fmt.Sprintf("%d 台在线 · 共 %d 台", count, len(p.devices))
	if s.ScanState == "error" {
		scan = "扫描失败"
		if s.ScanReason == "DEVICE_LIMIT" {
			scan = "设备超出上限"
		}
	}
	report := "等待回执"
	switch {
	case s.Register:
		report = "未连接 ERP"
	case s.ReportState == "failed":
		report = "上报失败 · 重试中"
	case s.ReportState == "sent":
		report = fmt.Sprintf("已接收 %d 台", s.ReportedCount)
		if p.unconfirmed() {
			report += " · 待核对归属"
		}
	case s.State == "retrying":
		report = "正在重试"
	}
	channel := "已连接"
	switch {
	case s.Paused:
		channel = "已暂停"
	case !s.GatewayOnline:
		channel = "通道未连接"
	case !s.PolicyAllowed:
		channel = "策略未就绪"
	case len(p.sessions) > 0:
		channel = fmt.Sprintf("%d 路远控中", len(p.sessions))
	}
	p.put("scan", "手机连接  ·  ADB\n"+scan)
	p.put("report", "ERP 上报\n"+report)
	p.put("channel", "远控通道\n"+channel)
	for _, k := range []string{"scan", "report", "channel"} {
		win.InvalidateRect(win.HWND(p.fields[k]), nil, false)
	}
}

var eventFilters = []string{"allEvents", "deviceEvents", "sessionEvents", "serverEvents"}

func (p *panel) logFilterButtons() {
	if p.logFilter == "" {
		p.logFilter = "allEvents"
	}
	for _, key := range eventFilters {
		p.enable(p.logFilter != key, key)
	}
}
func (p *panel) filterLogs() {
	p.logFilterButtons()
	var lines []string
	for _, s := range p.lines {
		keep := false
		switch p.logFilter {
		case "deviceEvents":
			keep = strings.Contains(s, "ADB") || strings.Contains(s, "USB") || strings.Contains(s, "手机连接")
		case "sessionEvents":
			keep = strings.Contains(s, "远控") || strings.Contains(s, "视频")
		case "serverEvents":
			keep = strings.Contains(s, "心跳") || strings.Contains(s, "配置") || strings.Contains(s, "上报") || strings.Contains(s, "ERP") || strings.Contains(s, "策略")
		default:
			keep = true
		}
		if keep {
			lines = append(lines, s)
		}
	}
	p.put("logTitle", fmt.Sprintf("最近 %d 条记录   ·   最新在前", len(lines)))
	if len(lines) == 0 {
		lines = []string{"此分类暂无记录。选择「全部」查看最近事件。"}
	}
	p.put("events", strings.Join(lines, "\r\n"))
}
