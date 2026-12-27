package agent

import (
	"context"
	"encoding/json"
	"errors"
	"github.com/brakchen/tts-erp/tools/device_bridge/internal/adb"
	"github.com/brakchen/tts-erp/tools/device_bridge/internal/credential"
	"github.com/brakchen/tts-erp/tools/device_bridge/internal/enroll"
	"github.com/brakchen/tts-erp/tools/device_bridge/internal/localapi"
	"maps"
	"os"
	"path/filepath"
	"regexp"
	"slices"
	"sort"
	"strings"
	"sync"
	"time"
	"unicode/utf8"
)

type Controller struct {
	scanReport
	defaultERP                              bool
	streamCount                             int
	prunedDay                               string
	update                                  updateState
	SyncError                               string
	recent                                  []string
	latest                                  map[string]string
	nextRecovery                            time.Time
	ChannelID                               string
	Actor                                   string
	targets                                 map[string]string
	slots                                   map[string]*streamSlot
	streamEnds                              map[string]streamEnd
	mu                                      sync.Mutex
	Policy, Verified                        bool
	Ack                                     Receipt
	AckAt                                   time.Time
	Pending                                 int
	Dir                                     string
	Local                                   Local
	State, MaskedID, LastError, SID, Serial string
	Last, Next                              time.Time
	Applied, Target                         int64
	Presence, Poll                          int
	Seen                                    []adb.Device
	Wake                                    chan struct{}
	Trigger                                 func()
	Stop                                    func(string)
	Register                                bool
}

var bad = errors.New("INVALID_REQUEST")
var serialPattern = regexp.MustCompile("^[A-Za-z0-9]{4,64}$")

// All access is under c.mu. Keep one record per real SID for at most one
// maximum lease. A tray click can race the loss of the old video socket.
const maxStreamHistory = 4096

type streamEnd struct {
	until time.Time
	local bool
}

func (c *Controller) recentStream(sid string, now time.Time) bool {
	return now.Before(c.streamEnds[sid].until)
}

func (c *Controller) rememberEnd(sid string, local bool) {
	if c.streamEnds == nil {
		c.streamEnds = make(map[string]streamEnd)
	}
	c.streamEnds[sid] = streamEnd{time.Now().Add(90 * time.Second), local || c.streamEnds[sid].local}
}

func (c *Controller) sessionList() []streamSlot {
	var list []streamSlot
	for _, s := range c.slots {
		list = append(list, *s)
	}
	sort.Slice(list, func(i, j int) bool { return list[i].Serial < list[j].Serial })
	return list
}
func (c *Controller) handle(ctx context.Context, r localapi.Request) (any, error) {
	c.mu.Lock()
	defer c.mu.Unlock()
	if ctx.Err() != nil {
		return nil, errors.New("TIMEOUT")
	}
	a := r.Args
	if len(a) == 0 {
		a = json.RawMessage("{}")
	}
	if len(a) == 0 || a[0] != '{' {
		return nil, bad
	}
	cfg := c.Local
	cfg.Managed = maps.Clone(cfg.Managed)
	cfg.Aliases = maps.Clone(cfg.Aliases)
	if cfg.Managed == nil {
		cfg.Managed = map[string]bool{}
	}
	if cfg.Aliases == nil {
		cfg.Aliases = map[string]string{}
	}
	if cfg.LogDays == 0 {
		cfg.LogDays = 7
	}
	if cfg.Port == 0 {
		cfg.Port = 5037
	}
	if r.Op != "device.set" && r.Op != "enroll" && r.Op != "settings.set" && r.Op != "disconnect" && localapi.Decode(a, &struct{}{}) != nil {
		return nil, bad
	}
	switch r.Op {
	case "pause", "resume", "settings.set", "device.set", "enroll":
		if time.Now().Before(c.update.maintenance) || switchPending() {
			return nil, errors.New("AGENT_UPDATING")
		}
	}
	switch r.Op {
	case "update.check":
		c.update.wanted = true
		return true, nil
	case "update.defer":
		c.update.deferUntil = time.Now().Add(time.Hour)
		c.update.ready = nil
		return true, nil
	case "update.editing":
		c.update.busyUntil = time.Now().Add(15 * time.Second)
		c.update.ready = nil
		return true, nil
	case "update.pending":
		return c.update.ready, nil
	case "update.claim":
		u := &c.update
		if u.ready == nil || u.claim == nil || !c.idle(time.Now()) || time.Since(u.idleSince) < time.Minute {
			return nil, bad
		}
		// Do not hold the controller lock during network I/O.
		pending, prepare := u.ready, u.claim
		c.mu.Unlock()
		ok := prepare(ctx)
		c.mu.Lock()
		if !ok || ctx.Err() != nil || u.ready != pending || !c.idle(time.Now()) || time.Since(u.idleSince) < time.Minute {
			return nil, bad
		}
		u.maintenance = time.Now().Add(2 * time.Minute)
		u.ready = nil
		return map[string]any{"release": pending, "localVersion": c.Local.Version, "paused": c.Local.Paused, "agentId": c.MaskedID}, nil
	case "status":
		host, _ := os.Hostname()
		return map[string]any{
			"defaultERP": c.defaultERP,
			"lastScan":   c.lastScan, "scanState": c.scanState, "scanReason": c.scanReason, "reportState": c.reportState, "reportedCount": len(c.reported),
			"clientVersion": enroll.Version, "updateMessage": c.update.message, "lastCheck": c.update.checked, "state": c.State, "syncError": c.SyncError, "gatewayOnline": c.ChannelID != "", "register": c.Register, "actorLabel": c.Actor, "sessionDevice": c.Serial,
			"policyAllowed": c.State == "connected" && c.Policy, "verified": c.Verified, "receiptAt": c.AckAt, "receiptResult": c.Ack.Result, "receiptVersion": c.Ack.Target, "receiptReason": c.Ack.Reason, "pending": c.Pending, "hostname": host, "agentId": c.MaskedID, "lastReport": c.Last, "sessions": c.sessionList(), "activeSession": c.SID, "lastError": c.LastError, "appliedVersion": c.Applied, "targetVersion": c.Target, "presenceSeconds": c.Presence, "pollSeconds": c.Poll, "nextSync": c.Next, "paused": cfg.Paused, "localVersion": cfg.Version}, nil
	case "config.show":
		exe, _ := os.Executable()
		cfg.ADBDir = filepath.Join(filepath.Dir(exe), "platform-tools")
		return map[string]any{"localVersion": cfg.Version, "logDays": cfg.LogDays, "adbPort": cfg.Port, "adbDirectory": cfg.ADBDir, "wifi": cfg.WiFi, "presenceSeconds": c.Presence, "pollSeconds": c.Poll, "source": "device.agent.v1", "paused": cfg.Paused}, nil
	case "devices":
		selected, _ := cfg.reporting(c.Seen)
		all := map[string]string{}
		for k := range cfg.Managed {
			all[k] = "offline"
		}
		for _, d := range c.Seen {
			all[d.Serial] = d.State
		}
		list := make([]map[string]any, 0, len(all))
		for k, v := range all {
			remote, managed := selected[k]
			if !managed {
				remote, managed = cfg.Managed[k]
			}
			route, reported := c.reported[k]
			list = append(list, map[string]any{"serial": k, "alias": cfg.Aliases[k], "managed": managed, "remoteAllowed": remote, "adbState": v, "reported": reported, "routeState": route})
		}
		sort.Slice(list, func(i, j int) bool { return list[i]["serial"].(string) < list[j]["serial"].(string) })
		return map[string]any{"localVersion": cfg.Version, "items": list}, nil
	case "config.sync":
		if c.Trigger == nil {
			return nil, errors.New("NOT_CONNECTED")
		}
		c.Trigger()
		return map[string]bool{"queued": true}, nil
	case "diagnose", "logs":
		return c.diagnostics(r.Op)
	case "disconnect":
		var args struct{ SID string }
		if localapi.Decode(a, &args) != nil || args.SID == "" {
			return nil, bad
		}
		// An ended stream can be between retries. Never allocate records
		// from arbitrary local API input, only from a slot or known SID.
		if c.recentStream(args.SID, time.Now()) {
			c.rememberEnd(args.SID, true)
		}
		for _, slot := range c.slots {
			if slot.SID == args.SID {
				c.rememberEnd(slot.SID, true)
				c.eventLocked("stream.local", slot.attempt)
				slot.stop(args.SID)
			}
		}
		if args.SID == c.SID && c.Stop != nil {
			c.rememberEnd(c.SID, true)
			c.Stop(c.SID)
		}
		return map[string]bool{"disconnected": true}, nil
	}
	if r.Version == nil || (*r.Version != cfg.Version && !(r.Op == "pause" && *r.Version >= 0 && *r.Version < cfg.Version)) {
		return nil, errors.New("LOCAL_VERSION_CONFLICT")
	}
	switch r.Op {
	case "enroll":
		var args struct {
			Base, Code, Token, DisplayName string
			Confirm                        bool
		}
		if !c.Register || localapi.Decode(a, &args) != nil || !args.Confirm {
			return nil, bad
		}
		manager := enroll.New(c.Dir, HTTPClient())
		if args.Token != "" {
			if args.Code != "" {
				return nil, bad
			}
			if err := manager.Register(ctx, args.Base, args.Token, args.DisplayName); err != nil {
				return nil, err
			}
			c.Register = false
			select {
			case c.Wake <- struct{}{}:
			default:
			}
			c.record(r.Op)
			return map[string]bool{"registered": true}, nil
		}
		if err := manager.Stage(args.Base, args.Code); err != nil {
			return nil, err
		}
		c.Register = false
	case "device.set":
		var args struct {
			Serial, Alias          string
			Managed, RemoteAllowed *bool
		}
		if localapi.Decode(a, &args) != nil || !serialPattern.MatchString(args.Serial) || args.Managed == nil || args.RemoteAllowed == nil || strings.TrimSpace(args.Alias) == "" || utf8.RuneCountInString(args.Alias) > 32 {
			return nil, bad
		}
		selected, _ := cfg.reporting(c.Seen)
		if *args.RemoteAllowed && !selected[args.Serial] && !cfg.Managed[args.Serial] && (!c.Policy || c.State != "connected") {
			return nil, errors.New("POLICY_DISABLED")
		}
		cfg.Aliases[args.Serial] = strings.TrimSpace(args.Alias)
		if *args.Managed {
			cfg.Managed[args.Serial] = *args.RemoteAllowed
		} else {
			delete(cfg.Managed, args.Serial)
		}
		if len(cfg.Managed) > 200 {
			return nil, bad
		}
		if slot := c.slots[args.Serial]; slot != nil && (!*args.Managed || !*args.RemoteAllowed) {
			slot.stop(slot.SID)
		}
		if (!*args.Managed || !*args.RemoteAllowed) && args.Serial == c.Serial && c.Stop != nil {
			c.Stop(c.SID)
		}
	case "pause", "resume":
		cfg.Paused = r.Op == "pause"
		if cfg.Paused {
			c.stopAll()
		}
	case "settings.set":
		if c.SID != "" {
			return nil, errors.New("DEVICE_BUSY")
		}
		var args struct {
			LogDays, ADBPort *int
			ADBDirectory     *string
			WiFi             *[]string
		}
		if localapi.Decode(a, &args) != nil {
			return nil, bad
		}
		if args.LogDays != nil {
			cfg.LogDays = *args.LogDays
		}
		if args.ADBPort != nil {
			cfg.Port = *args.ADBPort
		}
		if cfg.LogDays < 1 || cfg.LogDays > 30 || cfg.Port < 1 || cfg.Port > 65535 {
			return nil, bad
		}
		if args.ADBDirectory != nil {
			exe, err := os.Executable()
			trusted := filepath.Join(filepath.Dir(exe), "platform-tools")
			if err != nil || !filepath.IsAbs(*args.ADBDirectory) || filepath.Clean(*args.ADBDirectory) != trusted {
				return nil, bad
			}
			info, err := os.Lstat(trusted)
			if err != nil || !info.IsDir() || info.Mode()&os.ModeSymlink != 0 {
				return nil, bad
			}
			cfg.ADBDir = trusted
		}
		if args.WiFi != nil {
			if len(*args.WiFi) > 200 {
				return nil, bad
			}
			cfg.WiFi = nil
			for _, address := range *args.WiFi {
				ep, e := adb.Endpoint(address)
				if e != nil {
					return nil, bad
				}
				cfg.WiFi = append(cfg.WiFi, ep)
			}
		}
		if cfg.Port != c.Local.Port && args.ADBPort != nil {
			probe := adb.Scanner{Port: cfg.Port}
			if _, e := probe.Scan(ctx); e != nil {
				return nil, errors.New("ADB_UNAVAILABLE")
			}
		}
	default:
		return nil, bad
	}
	cfg.Version++
	if err := credential.Save(c.Dir, "local.dat", cfg); err != nil {
		if r.Op == "pause" {
			c.Local.Paused = true
			c.LastError = "PAUSE_NOT_SAVED"
			return nil, errors.New(c.LastError)
		}
		return nil, err
	}
	c.Local = cfg
	c.pendingReport()
	c.record(r.Op)
	select {
	case c.Wake <- struct{}{}:
	default:
	}
	return map[string]int64{"localVersion": cfg.Version}, nil
}

func (c *Controller) record(op string) bool {
	if c.Dir == "" {
		return false
	}
	now := time.Now().UTC()
	name := "events-" + now.Format("2006-01-02") + ".log"
	if c.prunedDay != name || op == "settings.set" {
		c.prunedDay = name
		c.pruneEvents(now)
	}
	path := filepath.Join(c.Dir, name)
	line := now.Format(time.RFC3339) + " " + op + "\n"
	if info, e := os.Lstat(path); e == nil && (!info.Mode().IsRegular() || info.Size()+int64(len(line)) > 65536) {
		return false
	}
	f, e := os.OpenFile(path, os.O_CREATE|os.O_APPEND|os.O_WRONLY, 0600)
	if e != nil {
		return false
	}
	_, e = f.WriteString(line)
	return f.Close() == nil && e == nil
}

func (c *Controller) pruneEvents(now time.Time) {
	files, _ := filepath.Glob(filepath.Join(c.Dir, "events-????-??-??.log"))
	for _, file := range files {
		day, e := time.Parse("events-2006-01-02.log", filepath.Base(file))
		if e == nil && day.Before(now.Truncate(24*time.Hour).AddDate(0, 0, 1-max(1, c.Local.LogDays))) {
			os.Remove(file)
		}
	}
}

func (c *Controller) diagnostics(op string) (any, error) {
	// Fixed fields only. Never copy raw process output or arbitrary files.

	lines := []string{}
	if c.Dir != "" {
		files, _ := filepath.Glob(filepath.Join(c.Dir, "events-????-??-??.log"))
		first := time.Now().UTC().Truncate(24*time.Hour).AddDate(0, 0, 1-max(1, c.Local.LogDays))
		for i := len(files) - 1; i >= 0 && len(lines) < 100; i-- {
			file := files[i]
			day, err := time.Parse("events-2006-01-02.log", filepath.Base(file))
			if err != nil || day.Before(first) || day.After(time.Now().UTC()) {
				continue
			}
			if info, e := os.Lstat(file); e == nil && info.Mode().IsRegular() && info.Size() < 70000 {
				data, _ := os.ReadFile(file)
				rows := strings.Split(string(data), "\n")
				for j := len(rows) - 1; j >= 0 && len(lines) < 100; j-- {
					if rendered := localEvent(rows[j]); rendered != "" {
						lines = append(lines, rendered)
					}
				}
			}
		}
	}
	live := slices.Clone(c.recent)
	slices.Reverse(live)
	lines = append(lines, live...)
	sort.SliceStable(lines, func(i, j int) bool { return lines[i][:19] > lines[j][:19] })
	lines = lines[:min(100, len(lines))]
	if op == "logs" {
		return lines, nil
	}
	summary := map[string]any{
		"lastScan":        c.lastScan,
		"scanState":       c.scanState,
		"scanReason":      c.scanReason,
		"reportState":     c.reportState,
		"reportedCount":   len(c.reported),
		"state":           c.State,
		"version":         enroll.Version,
		"managedCount":    c.managedCount(),
		"scannedCount":    len(c.Seen),
		"targetVersion":   c.Target,
		"policyVerified":  c.Verified,
		"policyAllowed":   c.Policy,
		"pendingReceipts": c.Pending,
		"gatewayOnline":   c.ChannelID != "",
		"nextConfigSync":  c.Next,
		"latest":          c.latest,
		"recentEvents":    lines,
		"lastReport":      c.Last,
		"appliedVersion":  c.Applied,
		"paused":          c.Local.Paused,
	}
	data, _ := json.MarshalIndent(summary, "", "  ")
	f, e := os.CreateTemp(c.Dir, ".export-*")
	if e != nil {
		return nil, credential.ErrAccess
	}
	defer os.Remove(f.Name())
	_, e = f.Write(data)
	closed := f.Close()
	if e != nil || closed != nil || os.Rename(f.Name(), filepath.Join(c.Dir, "diagnostics.json")) != nil {
		return nil, credential.ErrAccess
	}
	return map[string]string{"file": filepath.Join(c.Dir, "diagnostics.json")}, nil
}
