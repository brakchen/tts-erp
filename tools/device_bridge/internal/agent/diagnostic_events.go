package agent

import (
	"context"
	"errors"
	"fmt"
	"github.com/brakchen/tts-erp/tools/device_bridge/internal/adb"
	"github.com/brakchen/tts-erp/tools/device_bridge/internal/erp"
	"strconv"
	"strings"
	"time"
)

func (c *Controller) managedCount() int {
	n := len(c.Local.Managed)
	selected, _ := c.Local.reporting(c.Seen)
	for _, d := range c.Seen {
		if _, saved := c.Local.Managed[d.Serial]; saved {
			continue
		}
		if _, ok := selected[d.Serial]; ok {
			n++
		}
	}
	return n
}

const localTime = "2006-01-02 15:04:05"

// The durable format is deliberately restricted. The reader never displays
// arbitrary text from a file, even when a local event log is malformed.
var eventLabels = map[string]string{
	"start": "服务启动", "stop": "服务停止", "enroll": "注册助手",
	"device.set": "保存设备设置", "settings.set": "保存本机参数",
	"pause": "暂停本机远控", "resume": "恢复本机远控",
	"scan.change":    "ADB 设备变化 · 接入 %d 台，移除 %d 台，状态变化 %d 台",
	"scan.fail":      "ADB 扫描失败 · 未获得完整设备列表，请检查 ADB 服务和连接",
	"scan.limit":     "ADB 扫描失败 · 超过 200 台设备上限",
	"scan.back":      "ADB 扫描恢复 · 发现 %d 台设备",
	"report.ok":      "设备上报 · ERP 收到 %d 台，归属本机 %d 台，待核对归属 %d 台，其他 %d 台",
	"report.old":     "设备上报 · ERP 收到 %d 台，未返回设备归属",
	"report.fail":    "心跳上报失败 · HTTP 状态 %d，等待重试",
	"report.timeout": "心跳上报失败 · 请求超时，请检查 ERP 网络",
	"report.network": "心跳上报失败 · 未收到有效响应，请检查 ERP 连接",
	"route.up":       "远控通道已连接", "route.down": "远控通道已断开，正在重连",
	"channel.http":    "远控通道 · WebSocket 握手失败，HTTP %d",
	"channel.timeout": "远控通道 · WebSocket 握手超时，请检查网络和代理",
	"channel.network": "远控通道 · 无法连接网关，请检查网络和证书",
	"channel.hello":   "远控通道 · 网关未确认连接，请检查网关状态和助手版本",
	"stream.http":     "远控视频 · WebSocket 握手失败，HTTP %d",
	"stream.timeout":  "远控视频 · WebSocket 握手超时，请检查网络和代理",
	"stream.network":  "远控视频 · 无法连接网关，请检查网络和证书",
	"stream.gateway":  "远控视频 · 无法向网关发送会话信息",
	"stream.lease":    "远控视频 · 会话续期失败，请重新连接",
	"stream.send":     "远控视频 · 向网关发送画面失败，请检查网络",
	"stream.rejected": "远控输入 · 有操作未能发送到手机，请检查手机状态",
	"stream.request":  "远控 #%d · 收到请求，正在连接手机",
	"stream.ready":    "远控 #%d · 手机通道就绪，耗时 %d 毫秒",
	"stream.reduced":  "远控 #%d · 正在恢复连接，已降低画质以减少网络积压",
	"stream.direct":   "远控 #%d · 局域网直连发送视频 %d KiB",
	"stream.skipped":  "远控 #%d · 已跳过 %d 个过期视频包，从最新画面继续上传",
	"stream.finish":   "远控 #%d · 会话结束，持续 %d 秒，收到 %d 个视频帧",
	"stream.upload":   "远控 #%d · 已写入视频通道 %d KiB，关键帧 %d 个，最长写入 %d 毫秒",
	"stream.busy":     "远控 #%d · 该手机已有正在进行的会话",
	"stream.policy":   "远控 #%d · ERP 状态或策略未就绪，请检查同步状态",
	"stream.blocked":  "远控 #%d · 本机已暂停、未上报或未允许远控",
	"stream.offline":  "远控 #%d · 手机未在线，请检查 USB 连接及调试授权",
	"stream.changed":  "远控 #%d · 手机连接已变化，停止当前会话",
	"stream.updating": "远控 #%d · 正在安装更新，请稍后重试",
	"stream.identity": "远控 #%d · 会话标识或有效期异常，请重新连接",
	"stream.cancel":   "远控 #%d · 建立连接时请求已取消",
	"stream.pin":      "远控 #%d · ADB 设备核验失败，请检查手机是否仍在线",
	"stream.asset":    "远控 #%d · 投屏组件校验失败，请检查助手安装",
	"stream.push":     "远控 #%d · 发送投屏组件失败，请检查调试授权和手机空间",
	"stream.launch":   "远控 #%d · 手机端投屏服务启动失败",
	"stream.video":    "远控 #%d · 等待手机视频通道超时",
	"stream.input":    "远控 #%d · 手机控制通道连接失败",
	"stream.bind":     "远控 #%d · 会话绑定或唤醒屏幕失败",
	"stream.local":    "远控 #%d · 已从本机断开",

	"stream.receive":   "远控指令 · 从网关接收指令或续租时网络中断",
	"stream.keepalive": "远控指令 · 无法向网关发送保活消息，请检查网络",
}

func localEvent(line string) string {
	if len(line) < 22 || len(line) > 128 || line[20] != ' ' {
		return ""
	}
	t, err := time.Parse(time.RFC3339, line[:20])
	parts := strings.Split(line[21:], " ")
	label := eventLabels[parts[0]]
	if err != nil || label == "" || len(parts)-1 != strings.Count(label, "%d") {
		return ""
	}
	args := make([]any, 0, len(parts)-1)
	for _, token := range parts[1:] {
		n, err := strconv.ParseUint(token, 10, 32)
		if err != nil {
			return ""
		}
		args = append(args, n)
	}
	return t.Local().Format(localTime) + " " + fmt.Sprintf(label, args...)
}

func (c *Controller) event(code string, counts ...int) {
	c.mu.Lock()
	defer c.mu.Unlock()
	c.eventLocked(code, counts...)
}

func (c *Controller) eventLocked(code string, counts ...int) {
	if eventLabels[code] == "" {
		return
	}
	body := code
	for _, n := range counts {
		body += " " + strconv.Itoa(n)
	}
	line := localEvent(time.Now().UTC().Format(time.RFC3339) + " " + body)
	if line == "" {
		return
	}
	if c.latest == nil {
		c.latest = make(map[string]string)
	}
	group, _, _ := strings.Cut(code, ".")
	stage := map[string]string{"channel": "远控通道", "route": "远控通道", "stream": "远控会话", "report": "设备上报", "scan": "设备变化"}[group]
	if stage != "" {
		// Deduplicate recurring channel dial failures, not individual sessions.
		if group == "channel" && c.latest[stage] == line[20:] {
			return
		}
		c.latest[stage] = line[20:]
	}
	if !c.record(body) {
		// Keep a bounded live view even if today's file hit the size cap.
		c.remember(line)
	}
}

// Only fixed descriptions and counters enter the export. Never log a raw
// response, URL, device identifier, credential or arbitrary error message.
func (c *Controller) trace(stage, detail string) {
	c.mu.Lock()
	defer c.mu.Unlock()
	c.traceLocked(stage, detail)
}
func (c *Controller) traceLocked(stage, detail string) {
	if c.latest == nil {
		c.latest = make(map[string]string)
	}
	if c.latest[stage] == detail {
		return
	}
	c.latest[stage] = detail
	c.remember(time.Now().Format(localTime) + " " + stage + " " + detail)
}
func (c *Controller) remember(line string) {
	c.recent = append(c.recent, line)
	if len(c.recent) > 80 {
		c.recent = c.recent[1:]
	}
}

func (r *Reporter) logScan(list []adb.Device, devices []map[string]any, snapshot map[string]any, skipped int) {
	if r.event != nil {
		r.changes(list, snapshot)
	}
	if r.trace == nil {
		return
	}
	online, pending := 0, 0
	for _, d := range list {
		switch d.State {
		case "device":
			online++
		case "unauthorized":
			pending++
		}
	}
	msg := fmt.Sprintf("发现 %d 台，在线 %d 台，待授权 %d 台，计划上报 %d 台", len(list), online, pending, len(devices))
	if skipped > 0 {
		msg += fmt.Sprintf("，达到 200 台上限，跳过 %d 台自动发现设备", skipped)
	}
	switch snapshot["reasonCode"] {
	case "DEVICE_LIMIT":
		msg += "，超过 200 台，本次不报设备"
	case "ADB_UNAVAILABLE":
		msg += "，扫描不完整，请检查 ADB 服务和连接，本次不报设备"
	}
	r.trace("ADB 扫描", msg)
}

func (r *Reporter) changes(list []adb.Device, snapshot map[string]any) {
	if snapshot["scan"] == "error" {
		if r.scanReason != snapshot["reasonCode"] {
			if snapshot["reasonCode"] == "DEVICE_LIMIT" {
				r.event("scan.limit")
			} else {
				r.event("scan.fail")
			}
		}
		// A failed scan is not evidence that all phones disconnected.
		return
	}
	if r.scanState == "error" {
		r.event("scan.back", len(list))
	}
	next := make(map[string]string, len(list))
	added, changed := 0, 0
	for _, d := range list {
		next[d.Serial] = d.State
		if old, ok := r.lastGood[d.Serial]; !ok {
			added++
		} else if old != d.State {
			changed++
		}
	}
	removed := len(r.lastGood) + added - len(next)
	if r.lastGood != nil && (added+removed+changed > 0) {
		r.event("scan.change", added, removed, changed)
	}
	r.lastGood = next
}

// Keep the status short enough for the device table. Never show raw errors.
func syncReason(res erp.Result, err error) string {
	if errors.Is(err, context.DeadlineExceeded) {
		return "请求超时"
	}
	switch res.Code {
	case "POLICY_UNAVAILABLE":
		return "策略不可用"
	case "STALE_EPOCH":
		return "实例已失效"
	case "AGENT_REVOKED":
		return "主机已撤销"
	case "INVALID_CREDENTIAL":
		return "凭证失效"
	case "VERSION_CONFLICT":
		return "版本冲突"
	}
	switch err.Error() {
	case "ERP_NETWORK":
		return "网络连接失败"
	case "TLS_CERT_OR_CLOCK":
		return "证书或时间异常"
	case "CACHE_WRITE_FAILED":
		return "缓存写入失败"
	case "SCHEDULE_FAILED":
		return "调度参数异常"
	case "CONFIG_HEADERS", "CONFIG_UNEXPECTED_304":
		return "响应头异常"
	case "REVISION_CONFLICT":
		return "版本冲突"
	case "invalid device policy":
		return "配置格式错误"
	case "INVALID_HEARTBEAT", "INVALID_RESPONSE":
		return "响应校验失败"
	}
	switch res.Status {
	case 401:
		return "凭证失效"
	case 403:
		return "权限不足"
	case 404:
		return "接口不存在"
	case 429:
		return "请求过于频繁"
	case 0:
		return "请求未完成"
	default:
		return fmt.Sprintf("HTTP %d", res.Status)
	}
}

func (r *Reporter) syncError() string {
	for _, stage := range []string{"配置拉取", "配置回执", "心跳上报"} {
		if msg := r.failures[stage]; msg != "" {
			return msg
		}
	}
	return ""
}

func (r *Reporter) result(stage string, res erp.Result, err error, retry time.Time) {
	if err == nil {
		delete(r.failures, stage)
	} else {
		if r.failures == nil {
			r.failures = make(map[string]string)
		}
		r.failures[stage] = stage + " · " + syncReason(res, err)
	}
	if r.trace == nil {
		return
	}
	msg := "成功"
	if err != nil {
		msg = "失败"
		if errors.Is(err, context.DeadlineExceeded) {
			msg = "请求超时，请检查 ERP 网络"
		}
		switch res.Status {
		case 401, 403:
			msg = "凭证或权限校验失败"
		case 404:
			msg = "找不到请求的资源"
		case 429:
			msg = "请求过于频繁"
		}
		switch res.Code {
		case "POLICY_UNAVAILABLE":
			msg = "策略不可用，请在 ERP 客户机详情检查模板指派和发布状态（POLICY_UNAVAILABLE）"
		case "STALE_EPOCH":
			msg = "实例已过期（STALE_EPOCH）"
		default:
			switch err.Error() {
			case "ERP_NETWORK":
				msg = "网络连接失败，请检查地址和网络"
			case "TLS_CERT_OR_CLOCK":
				msg = "证书验证失败，请检查证书和系统时间"
			case "CACHE_WRITE_FAILED":
				msg = "写入配置缓存失败"
			case "SCHEDULE_FAILED":
				msg = "应用调度参数失败"
			case "INVALID_RESPONSE", "INVALID_HEARTBEAT", "CONFIG_HEADERS", "REVISION_CONFLICT", "CONFIG_UNEXPECTED_304", "invalid device policy":
				msg = "响应校验失败（" + err.Error() + "）"
			}
		}
	}
	if res.Status != 0 {
		msg += fmt.Sprintf(" HTTP %d", res.Status)
	}
	if err != nil && !retry.IsZero() {
		msg += "，下次重试 " + retry.Local().Format(localTime)
	}
	r.trace(stage, msg)
}
