package agent

import (
	"context"
	"fmt"
	"io"
	"math/rand/v2"
	"net/http"
	"os"
	"path/filepath"
	"runtime"
	"strings"
	"time"

	"github.com/brakchen/tts-erp/tools/device_bridge/internal/enroll"
	"github.com/brakchen/tts-erp/tools/device_bridge/internal/erp"
	"github.com/brakchen/tts-erp/tools/device_bridge/internal/updates"
)

func switchPending() bool {
	j := updates.Installed()
	return j.ID != "" && j.Result == ""
}
func updateResult() (string, string) { j := updates.Installed(); return j.Result, j.ID }
func blockedUpdate(seq int64) bool   { return updates.Installed().Sequence >= seq }

type offer struct {
	Generation int64
	Release    *updates.Envelope
}
type updateState struct {
	message, checked                              string
	wanted                                        bool
	busyUntil, idleSince, maintenance, deferUntil time.Time
	ready                                         *updates.Envelope
	claim                                         func(context.Context) bool
}

func (c *Controller) idle(now time.Time) bool {
	return c.State == "connected" && len(c.slots) == 0 && c.SID == "" && now.After(c.update.busyUntil) && now.After(c.update.deferUntil) && now.After(c.update.maintenance)
}
func (c *Controller) updateMessage(msg string) {
	c.mu.Lock()
	defer c.mu.Unlock()
	if msg != c.update.message {
		c.traceLocked("软件更新", msg)
		c.update.message = msg
	}
}
func (c *Controller) updateLoop(ctx context.Context, base, auth string) {
	if runtime.GOOS != "windows" || runtime.GOARCH != "amd64" || !strings.HasPrefix(base, "https://") || !erp.ValidBase(base) {
		return
	}
	exe, _ := os.Executable()
	if _, err := os.Stat(filepath.Join(filepath.Dir(exe), "SHA256SUMS.p7s")); err != nil {
		return
	}
	defer func() { c.mu.Lock(); c.update.ready = nil; c.update.claim = nil; c.mu.Unlock() }()
	call := func(ctx context.Context, path string, in, out any) (erp.Result, error) {
		return erp.Do(ctx, HTTPClient(), base, "/me/updates"+path, strings.TrimPrefix(auth, "Bearer "), "", in, out)
	}
	delay := time.Duration(30+rand.IntN(91)) * time.Second
	c.updateMessage("等待自动检查")
	if result, _ := updateResult(); result != "" {
		delay = 5 * time.Second
	}
	failures := 0
	tick := time.NewTicker(time.Second)
	defer tick.Stop()
	for ctx.Err() == nil {
		next := time.Now().Add(delay)
		for time.Now().Before(next) {
			select {
			case <-ctx.Done():
				return
			case <-tick.C:
			}
			c.mu.Lock()
			wanted := c.update.wanted
			c.update.wanted = false
			c.mu.Unlock()
			if wanted {
				break
			}
		}
		c.mu.Lock()
		c.update.checked = time.Now().Format("2006-01-02 15:04:05")
		c.mu.Unlock()
		var o offer
		r, err := call(ctx, "", nil, &o)
		delay = max(r.RetryAfter, time.Minute*[]time.Duration{1, 5, 15, 60}[min(3, failures)])
		failures++
		if err != nil {
			c.updateMessage(fmt.Sprintf("检查更新失败 %v，%d 分钟后重试", err, int(delay.Minutes())))
			continue
		}
		version := enroll.Version
		body := func() map[string]any {
			return map[string]any{"generation": o.Generation, "version": version, "requestId": enroll.ID()}
		}
		report := func(stage string) bool {
			b := body()
			b["stage"] = stage
			_, e := call(ctx, "/events", b, nil)
			return e == nil
		}
		normal := time.Duration(27+rand.IntN(7)) * time.Minute
		if result, id := updateResult(); result != "" {
			if result == "已更新" {
				c.updateMessage("已自动更新至 v" + version)
			} else {
				c.updateMessage(result + "，当前版本 v" + version)
			}
			b := body()
			b["stage"] = result
			b["requestId"] = id
			if _, e := call(ctx, "/events", b, nil); e != nil {
				continue
			}
		}
		if o.Release == nil {
			if result, _ := updateResult(); result == "" {
				c.updateMessage("当前已是最新可用版本 " + version)
				report("最新")
			}
			delay = normal
			failures = 0
			continue
		}
		m, err := o.Release.Verify(enroll.Version)
		if err != nil {
			c.updateMessage("验签失败，已保留原版本")
			report("验签失败")
			delay = normal
			continue
		}
		version = m.Version
		if blockedUpdate(m.Sequence) {
			c.updateMessage("已隔离失败版本 " + version + "，等待新版本")
			delay = normal
			continue
		}
		c.updateMessage("正在下载 " + version)
		report("下载中")
		if !c.download(ctx, base, auth, m) {
			report("下载失败")
			continue
		}
		failures = 0
		report("等待空闲")
		c.mu.Lock()
		c.update.idleSince = time.Now()
		c.mu.Unlock()
		retry := time.Now().Add(30 * time.Minute)
		prepare := func(ctx context.Context) bool {
			var lease struct{ Allowed, Withdrawn bool }
			t, cancel := context.WithTimeout(ctx, 3500*time.Millisecond)
			defer cancel()
			_, err := call(t, "/prepare", body(), &lease)
			if lease.Withdrawn {
				c.mu.Lock()
				c.update.wanted = true
				c.mu.Unlock()
			}
			return err == nil && lease.Allowed
		}
		for time.Now().Before(retry) {
			select {
			case <-ctx.Done():
				return
			case now := <-tick.C:
				c.mu.Lock()
				u := &c.update
				if u.wanted {
					u.wanted = false
					c.mu.Unlock()
					break
				}
				msg := version + " 已下载，连续空闲 60 秒后安装"
				if !c.idle(now) {
					u.idleSince = now
					u.ready = nil
					u.claim = nil
					switch {
					case now.Before(u.maintenance):
						msg = "正在更新，请稍候"
					case now.Before(u.deferUntil):
						msg = "已推迟至 " + u.deferUntil.Format("15:04")
					case len(c.slots) > 0:
						msg = fmt.Sprintf("%d 路远控结束后自动更新", len(c.slots))
					default:
						msg = "等待配置保存或服务恢复"
					}
				} else if now.Sub(u.idleSince) >= time.Minute {
					msg = "等待任务结束和安装检查"
					u.ready = o.Release
					u.claim = prepare
				}
				c.mu.Unlock()
				c.updateMessage(msg)
				continue
			}
			break
		}
		c.mu.Lock()
		c.update.ready = nil
		c.update.claim = nil
		c.mu.Unlock()
		delay = 0
	}
}

func (c *Controller) download(ctx context.Context, base, auth string, m updates.Metadata) bool {
	path := filepath.Join(c.Dir, m.SHA256+".zip")
	f, err := os.OpenFile(path, os.O_RDWR|os.O_CREATE, 0600)
	if err != nil {
		c.updateMessage("无法打开更新缓存，请检查磁盘权限")
		return false
	}
	defer f.Close()
	offset, _ := f.Seek(0, io.SeekEnd)
	if offset < m.Size {
		req, err := http.NewRequestWithContext(ctx, "GET", strings.TrimSuffix(base, "/")+"/v2/device-agents/me/updates/package", nil)
		if err != nil {
			return false
		}
		req.Header.Set("Authorization", auth)
		tag := "\"" + m.SHA256 + "\""
		if offset > 0 {
			req.Header.Set("Range", fmt.Sprintf("bytes=%d-", offset))
			req.Header.Set("If-Range", tag)
		}
		h := HTTPClient()
		h.Timeout = 5 * time.Minute
		resp, err := h.Do(req)
		if err != nil {
			c.updateMessage("下载失败，请检查网络，稍后重试")
			return false
		}
		defer resp.Body.Close()
		if resp.StatusCode == 200 {
			offset = 0
			f.Seek(0, 0)
		} else if resp.StatusCode != 206 || resp.Header.Get("Content-Range") != fmt.Sprintf("bytes %d-%d/%d", offset, m.Size-1, m.Size) {
			c.updateMessage(fmt.Sprintf("下载失败 HTTP %d", resp.StatusCode))
			return false
		}
		if resp.Header.Get("ETag") != tag || resp.ContentLength != m.Size-offset {
			c.updateMessage("更新包长度或版本不匹配")
			return false
		}
		for offset < m.Size {
			n, e := io.CopyN(f, resp.Body, min(512<<10, m.Size-offset))
			if e != nil {
				c.updateMessage("下载中断，请检查网络和可用磁盘空间")
				return false
			}
			offset += n
			c.updateMessage(fmt.Sprintf("正在下载 %s  %d%%", m.Version, offset*100/m.Size))
		}
	}
	f.Seek(0, 0)
	data, err := io.ReadAll(io.LimitReader(f, m.Size+1))
	if err != nil || !m.Valid(data) {
		f.Truncate(0)
		c.updateMessage("更新包哈希校验失败，已丢弃")
		return false
	}
	return true
}
