package channel

import (
	"context"
	"encoding/json"
	"errors"
	"io"
	"net"
	"sync"
	"sync/atomic"
	"time"

	"github.com/brakchen/tts-erp/tools/device_bridge/internal/control"
	"github.com/brakchen/tts-erp/tools/device_bridge/internal/localapi"
	"github.com/gorilla/websocket"
)

// Anchor to the start of hello so network delay cannot extend a lease.
func (c Client) deadline(until time.Time) time.Time {
	if c.serverTime.IsZero() {
		return until
	}
	return c.helloAt.Add(until.Sub(c.serverTime))
}

type openRequest struct {
	Type, SID, Serial, StreamID, ChannelID, ActorLabel string
	Epoch, Generation, RouteGeneration                 int64
	LeaseUntil                                         time.Time
}
type Device interface {
	Read() (*control.Meta, []byte, error)
	Input(control.Identity, []byte) error
	Renew(control.Identity, time.Time) error
	Done() <-chan struct{}
	Close()
}
type Start func(context.Context, control.Identity, string, time.Time) (Device, error)
type running struct {
	sid    string
	cancel context.CancelFunc
}
type streams struct {
	sync.Mutex
	active map[string]running
}

func (s *streams) stop() {
	s.Lock()
	defer s.Unlock()
	for _, r := range s.active {
		r.cancel()
	}
}
func (s *streams) handle(ctx context.Context, c Client, channelID string, raw []byte) error {
	var req openRequest
	if localapi.Decode(raw, &req) != nil || !uuid.MatchString(req.StreamID) || !uuid.MatchString(req.SID) {
		return invalid
	}
	s.Lock()
	defer s.Unlock()
	previous, ok := s.active[req.StreamID]
	if req.Type == "close" {
		if ok && previous.sid == req.SID {
			previous.cancel()
		}
		return nil
	}
	req.LeaseUntil = c.deadline(req.LeaseUntil)
	if c.Start == nil || ok || len(s.active) >= 200 || req.ChannelID != channelID || req.Epoch != c.Epoch || req.Generation < 1 || req.RouteGeneration < 1 || req.Serial == "" || time.Until(req.LeaseUntil) <= 0 || time.Until(req.LeaseUntil) > 90*time.Second {
		return invalid
	}
	child, cancel := context.WithCancel(ctx)
	s.active[req.StreamID] = running{req.SID, cancel}
	go func() {
		defer cancel()
		c.stream(child, req)
		s.Lock()
		delete(s.active, req.StreamID)
		s.Unlock()
	}()
	return nil
}

// Only a failed socket write can request network recovery. In particular
// gorilla's ErrCloseSent can follow an explicit gateway close.
func networkWriteError(err error) bool {
	if errors.Is(err, net.ErrClosed) || errors.Is(err, context.Canceled) {
		return false
	}
	var op *net.OpError
	var network net.Error
	return errors.Is(err, io.EOF) || errors.Is(err, io.ErrShortWrite) ||
		(errors.As(err, &op) && op.Op == "write") ||
		(errors.As(err, &network) && network.Timeout())
}

func (c Client) stream(parent context.Context, req openRequest) {
	ctx, cancel := context.WithCancel(parent)
	defer cancel()
	id := control.Identity{SID: req.SID, StreamID: req.StreamID, Serial: req.Serial}
	bound := false
	defer func() {
		if !bound && parent.Err() == nil && c.denied != nil {
			c.denied(req)
		}
	}()
	device, e := c.Start(ctx, id, req.ActorLabel, req.LeaseUntil)
	if e != nil {
		return
	}
	defer device.Close()
	ws, e := c.dial(ctx, "stream")
	if e != nil {
		return
	}
	defer ws.Close()
	if send(ws, map[string]any{"type": "bind", "streamId": req.StreamID, "channelId": req.ChannelID, "sid": req.SID, "generation": req.Generation, "epoch": req.Epoch}) != nil {
		c.failed(ctx, "stream.gateway")
		return
	}
	bound = true
	var writer sync.Mutex
	var path videoPath
	input := device.Input
	if taps, ok := device.(interface {
		InputWithTap(control.Identity, []byte) error
	}); ok && c.atomicTap {
		input = taps.InputWithTap
		path.atomicTap = true
	}
	if addr, ok := ws.LocalAddr().(*net.TCPAddr); ok && c.directVideo && addr.IP.To4() != nil && addr.IP.IsPrivate() {
		path.local = addr.IP
	}
	defer path.close()
	var lease atomic.Pointer[time.Time]
	lease.Store(&req.LeaseUntil)
	allowed := func() bool {
		select {
		case <-device.Done():
			return false
		default:
			until := lease.Load()
			return ctx.Err() == nil && until != nil && time.Now().Before(*until)
		}
	}
	writeFailed := func(err error) {
		if c.network != nil && networkWriteError(err) && allowed() {
			c.network(req, allowed)
		}
		c.failed(ctx, "stream.send")
	}
	go func() {
		select {
		case <-ctx.Done():
		case <-device.Done():
		}
		ws.Close()
		device.Close()
	}()
	go func() {
		defer cancel()
		warned := false
		offered := false
		for {
			raw, e := read(ws)
			if e != nil {
				return
			}
			var msg struct {
				Type       string
				LeaseUntil time.Time
			}
			if json.Unmarshal(raw, &msg) != nil {
				return
			}
			if msg.Type == "rtcOffer" {
				var offer struct{ Type, SDP string }
				if !offered && path.local != nil && allowed() && localapi.Decode(raw, &offer) == nil {
					offered = true
					go path.answer(ctx, offer.SDP, func(answer string) bool {
						writer.Lock()
						defer writer.Unlock()
						return allowed() && send(ws, map[string]string{"type": "rtcAnswer", "sdp": answer}) == nil
					})
				}
				continue
			}
			if msg.Type == "lease" {
				until := c.deadline(msg.LeaseUntil)
				if localapi.Decode(raw, &msg) != nil || device.Renew(id, until) != nil {
					lease.Store(nil)
					c.failed(ctx, "stream.lease")
					return
				}
				lease.Store(&until)
			} else if input(id, raw) != nil && !warned {
				c.failed(ctx, "stream.rejected")
				warned = true
			}
		}
	}()
	stats, _ := device.(interface {
		RecordUpload(int, bool, time.Duration)
	})
	directStats, _ := device.(interface{ RecordDirect(int) })
	for ctx.Err() == nil {
		meta, frame, e := device.Read()
		if e != nil {
			return
		}
		if meta != nil {
			writer.Lock()
			err := send(ws, path.display(meta))
			writer.Unlock()
			if err != nil {
				writeFailed(err)
				return
			}
		}
		if len(frame) > 0 {
			if len(frame) > control.MaxFrame {
				c.failed(ctx, "stream.send")
				return
			}
			if !allowed() {
				return
			}
			if path.route(frame) {
				if path.active && directStats != nil {
					directStats.RecordDirect(len(frame))
				}
				continue
			}
			started := time.Now()
			writer.Lock()
			ws.SetWriteDeadline(started.Add(4 * time.Second))
			err := ws.WriteMessage(websocket.BinaryMessage, frame)
			writer.Unlock()
			if err != nil {
				writeFailed(err)
				return
			}
			if stats != nil {
				stats.RecordUpload(len(frame), frame[0] == 2, time.Since(started))
			}
		}
	}
}
