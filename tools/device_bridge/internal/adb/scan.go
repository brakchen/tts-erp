package adb

import (
	"context"
	"errors"
	"fmt"
	"io"
	"net"
	"net/netip"
	"regexp"
	"sort"
	"strconv"
	"strings"
	"sync"
	"time"
)

var hardware = regexp.MustCompile("^[a-zA-Z0-9]{4,64}$")
var errScan = errors.New("ADB_UNAVAILABLE")

func strict(s string) ([]Device, error) {
	seen := map[string]bool{}
	for _, line := range strings.Split(s, "\n") {
		if line == "" {
			continue
		}
		fields := strings.Split(strings.TrimSuffix(line, "\r"), "\t")
		if len(fields) != 2 || fields[0] == "" || fields[1] == "" || seen[fields[0]] || strings.TrimSpace(fields[0]) != fields[0] {
			return nil, errScan
		}
		seen[fields[0]] = true
	}
	return Parse(s), nil
}

type Scanner struct {
	Port int
	// Only operator-specified private addresses are connected automatically.
	WiFi       []string
	Targets    map[string]string
	reconnect  time.Time
	cursor     int
	probeStart int
}

func Endpoint(address string) (string, error) {
	ip, err := netip.ParseAddr(address)
	if err != nil {
		ep, e := netip.ParseAddrPort(address)
		if e != nil || ep.Port() != 5555 {
			return "", errScan
		}
		ip = ep.Addr()
	}
	if ip.Is6() && ip.IsLinkLocalUnicast() {
		index, e := strconv.ParseUint(ip.Zone(), 10, 32)
		if e != nil || index == 0 || strconv.FormatUint(index, 10) != ip.Zone() {
			return "", errScan
		}
	} else if !ip.IsPrivate() || ip.Is4In6() || ip.Zone() != "" {
		return "", errScan
	}
	return netip.AddrPortFrom(ip, 5555).String(), nil
}
func (s *Scanner) request(ctx context.Context, commands ...string) (string, error) {
	c, err := (&net.Dialer{}).DialContext(ctx, "tcp", net.JoinHostPort("127.0.0.1", strconv.Itoa(s.Port)))
	if err != nil {
		return "", errScan
	}
	defer c.Close()
	stop := context.AfterFunc(ctx, func() { c.Close() })
	defer stop()
	for _, cmd := range commands {
		if _, err := fmt.Fprintf(c, "%04x%s", len(cmd), cmd); err != nil {
			return "", errScan
		}
		status := make([]byte, 4)
		if _, err := io.ReadFull(c, status); err != nil || string(status) != "OKAY" {
			return "", errScan
		}
	}
	if len(commands) == 1 {
		n, err := readADBLength(c)
		if err != nil || n > 1024 {
			return "", errScan
		}
		buf := make([]byte, n)
		_, err = io.ReadFull(c, buf)
		return string(buf), err
	}
	data, err := io.ReadAll(io.LimitReader(c, 128))
	return strings.TrimSpace(string(data)), err
}
func (s *Scanner) Scan(parent context.Context) ([]Device, error) {
	ctx, cancel := context.WithTimeout(parent, 3*time.Second)
	defer cancel()
	s.Targets = nil
	if s.Port == 0 {
		s.Port = 5037
	}
	list, err := query(ctx, "127.0.0.1", s.Port, true)
	if err != nil {
		return nil, errScan
	}
	if len(s.WiFi) > 0 && time.Now().After(s.reconnect) {
		s.reconnect = time.Now().Add(30 * time.Second)
		connected := map[string]bool{}
		for _, d := range list {
			connected[d.Serial] = d.State == "device"
		}
		changed := false
		// Bound reconnect work so one missing peer cannot starve USB or other addresses.
		retry, stop := context.WithTimeout(ctx, time.Second)
		defer stop()
		for i := 0; i < len(s.WiFi) && retry.Err() == nil; i++ {
			s.cursor %= len(s.WiFi)
			addr := s.WiFi[s.cursor]
			s.cursor++
			ep, e := Endpoint(addr)
			if e != nil {
				return nil, e
			}
			if !connected[ep] {
				if _, e = s.request(retry, "host:connect:"+ep); e != nil {
					continue
				}
				changed = true
			}
		}
		if changed {
			if updated, e := query(ctx, "127.0.0.1", s.Port, true); e == nil {
				list = updated
			}
		}
	}
	// Probe transports independently. Merge in ADB order to preserve USB priority.
	serials := make([]string, len(list))
	var wg sync.WaitGroup
	jobs := make(chan int, len(list))
	for i := 0; i < min(16, len(list)); i++ {
		wg.Add(1)
		go func() {
			defer wg.Done()
			for j := range jobs {
				if ctx.Err() != nil {
					return
				}
				probe, done := context.WithTimeout(ctx, 750*time.Millisecond)
				serial, e := s.request(probe, "host:transport:"+list[j].Serial, "shell:getprop ro.serialno")
				done()
				if e == nil {
					serials[j] = serial
				}
			}
		}()
	}
	for k := range list {
		j := (k + s.probeStart) % len(list)
		if ep, e := netip.ParseAddrPort(list[j].Serial); e == nil && ep.Port() == 5555 && list[j].State == "device" {
			jobs <- j
		}
	}
	close(jobs)
	wg.Wait()
	s.probeStart = (s.probeStart + 1) % max(1, len(list))
	targets := map[string]string{}
	devices := map[string]Device{}
	unresolved := false
	for i, d := range list {
		target := d.Serial
		ep, e := netip.ParseAddrPort(target)
		wifi := e == nil && ep.Port() == 5555
		if wifi {
			if d.State != "device" {
				continue
			}
			serial := serials[i]
			if !hardware.MatchString(serial) {
				unresolved = true
				continue
			}
			d.Serial = serial
		} else if !hardware.MatchString(target) {
			continue
		}
		if previous, ok := devices[d.Serial]; ok && previous.State == "device" && (wifi || d.State != "device") {
			continue
		}
		targets[d.Serial] = target
		devices[d.Serial] = d
	}

	out := make([]Device, 0, len(devices))
	for _, v := range devices {
		out = append(out, v)
	}
	sort.Slice(out, func(i, j int) bool { return out[i].Serial < out[j].Serial })
	s.Targets = targets
	if unresolved {
		return out, errScan
	}
	return out, nil
}
