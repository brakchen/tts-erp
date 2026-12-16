package agent

import (
	"fmt"
	"github.com/brakchen/tts-erp/tools/device_bridge/internal/adb"
	"github.com/brakchen/tts-erp/tools/device_bridge/internal/erp"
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

func localEvent(line string) string {
	t, _ := time.Parse(time.RFC3339, line[:20])
	labels := map[string]string{"start": "服务启动", "stop": "服务停止", "enroll": "注册助手", "device.set": "保存设备设置", "settings.set": "保存本机参数", "pause": "暂停本机远控", "resume": "恢复本机远控"}
	return t.Local().Format(localTime) + " " + labels[line[21:]]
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
	line := time.Now().Format(localTime) + " " + stage + " " + detail
	c.recent = append(c.recent, line)
	if len(c.recent) > 80 {
		c.recent = c.recent[1:]
	}
}

func (r *Reporter) logScan(list []adb.Device, devices []map[string]any, snapshot map[string]any, skipped int) {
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

func (r *Reporter) result(stage string, res erp.Result, err error, retry time.Time) {
	if r.trace == nil {
		return
	}
	msg := "成功"
	if err != nil {
		msg = "失败"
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
