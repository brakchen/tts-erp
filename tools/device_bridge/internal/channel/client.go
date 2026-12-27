package channel

import (
	"context"
	"crypto/tls"
	"encoding/json"
	"errors"
	"math/rand/v2"
	"net"
	"net/http"
	"regexp"
	"strings"
	"sync"
	"time"

	"github.com/brakchen/tts-erp/tools/device_bridge/internal/erp"
	"github.com/gorilla/websocket"
)

type Client struct {
	denied              func(openRequest)
	serverTime, helloAt time.Time
	Start               Start
	Base                string
	Epoch               int64
	Authorization       func() string
	TLS                 *tls.Config
	Changed             func()
	State               func(string)
	// Failure receives only a fixed stage and optional HTTP status. Never
	// expose addresses, credentials, raw websocket errors or message data.
	Failure func(string, ...int)
}

var invalid = errors.New("CHANNEL_UNAVAILABLE")
var uuid = regexp.MustCompile("^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")

func (c Client) failed(ctx context.Context, stage string, status ...int) {
	if c.Failure != nil && ctx.Err() == nil {
		c.Failure(stage, status...)
	}
}

func (c Client) dial(ctx context.Context, suffix string) (*websocket.Conn, error) {
	if !erp.ValidBase(c.Base) || c.Epoch <= 0 {
		return nil, invalid
	}
	url := "wss" + strings.TrimSuffix(strings.TrimPrefix(c.Base, "https"), "/") + "/v2/device-agents/me/" + suffix
	dialer := websocket.Dialer{HandshakeTimeout: 5 * time.Second, TLSClientConfig: c.TLS}
	ws, res, err := dialer.DialContext(ctx, url, http.Header{"Authorization": []string{c.Authorization()}})
	if err != nil {
		var network net.Error
		if res != nil {
			res.Body.Close()
			c.failed(ctx, suffix+".http", res.StatusCode)
		} else if errors.As(err, &network) && network.Timeout() {
			c.failed(ctx, suffix+".timeout")
		} else {
			c.failed(ctx, suffix+".network")
		}
		return nil, invalid
	}
	ws.SetReadLimit(8192)
	return ws, nil
}
func send(ws *websocket.Conn, body any) error {
	ws.SetWriteDeadline(time.Now().Add(5 * time.Second))
	return ws.WriteJSON(body)
}
func read(ws *websocket.Conn) ([]byte, error) {
	kind, b, e := ws.ReadMessage()
	if e != nil || kind != websocket.TextMessage || !json.Valid(b) {
		return nil, invalid
	}
	return b, nil
}
func (c Client) connect(ctx context.Context) error {
	ws, err := c.dial(ctx, "channel")
	if err != nil {
		return err
	}
	defer ws.Close()
	stop := context.AfterFunc(ctx, func() { ws.Close() })
	defer stop()
	ws.SetReadDeadline(time.Now().Add(5 * time.Second))
	c.helloAt = time.Now()
	if send(ws, map[string]any{"type": "hello", "protocol": 1, "epoch": c.Epoch}) != nil {
		c.failed(ctx, "channel.hello")
		return invalid
	}
	var reply struct {
		ServerTime      time.Time
		Type, ChannelID string
		Epoch           int64
	}
	raw, e := read(ws)
	if e != nil || json.Unmarshal(raw, &reply) != nil || reply.Type != "ready" || !uuid.MatchString(reply.ChannelID) || reply.Epoch != c.Epoch {
		c.failed(ctx, "channel.hello")
		return invalid
	}
	c.serverTime = reply.ServerTime
	c.State(reply.ChannelID)
	active := streams{active: map[string]running{}}
	defer active.stop()
	defer c.State("")
	var writer sync.Mutex
	signal := func(msg any) error { writer.Lock(); defer writer.Unlock(); return send(ws, msg) }
	c.denied = func(req openRequest) {
		if signal(map[string]string{"type": "close", "sid": req.SID, "streamId": req.StreamID}) != nil {
			ws.Close()
		}
	}
	quit := make(chan struct{})
	defer close(quit)
	go func() {
		tick := time.NewTicker(10 * time.Second)
		defer tick.Stop()
		for {
			select {
			case <-quit:
				return
			case <-tick.C:
				if signal(map[string]string{"type": "ping"}) != nil {
					ws.Close()
					return
				}
			}
		}
	}()
	ws.SetReadDeadline(time.Now().Add(30 * time.Second))
	for {
		raw, e = read(ws)
		var msg struct{ Type string }
		if e != nil || json.Unmarshal(raw, &msg) != nil {
			return invalid
		}
		switch msg.Type {
		case "pong":
			ws.SetReadDeadline(time.Now().Add(30 * time.Second))
		case "open", "close":
			if active.handle(ctx, c, reply.ChannelID, raw) != nil {
				return invalid
			}
		case "configChanged":
			c.Changed()
		default:
			return invalid
		}
	}
}
func (c Client) Run(ctx context.Context) {
	for attempt := 0; ctx.Err() == nil; attempt++ {
		start := time.Now()
		_ = c.connect(ctx)
		if time.Since(start) > 30*time.Second {
			attempt = 0
		}
		delay := time.Second << min(attempt, 5)
		select {
		case <-ctx.Done():
			return
		case <-time.After(delay + rand.N(delay/5)):
		}
	}
}
