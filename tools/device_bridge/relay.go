package main

import (
	"net"
	"sync"
	"time"

	"github.com/gorilla/websocket"
)

const (
	relayReadChunk     = 32 * 1024
	relayQueueChunks   = 128 // ~4 MiB of in-flight ADB bytes
	relayWriteDeadline = 30 * time.Second
	relayDrainDeadline = time.Second
	relayMaxPayload    = 8 * 1024 * 1024
)

// relay copies bytes between the browser WebSocket and one ADB Server TCP
// connection. ADB -> WebSocket goes through a bounded queue so a slow client
// applies TCP backpressure to the ADB server instead of growing memory; the
// queue size matches the Node bridge's 4 MiB pause threshold. When ADB closes,
// queued frames are drained (up to one second) before the WebSocket closes so
// a final response is not truncated by frp/Nginx.
func relay(ws *websocket.Conn, adb net.Conn) {
	queue := make(chan []byte, relayQueueChunks)
	done := make(chan struct{})
	var once sync.Once

	shutdown := func() {
		once.Do(func() {
			close(done)
			_ = adb.Close()
		})
	}

	// ADB Server -> queue
	go func() {
		defer close(queue)
		buffer := make([]byte, relayReadChunk)
		for {
			n, err := adb.Read(buffer)
			if n > 0 {
				chunk := make([]byte, n)
				copy(chunk, buffer[:n])
				select {
				case queue <- chunk:
				case <-done:
					return
				}
			}
			if err != nil {
				return
			}
		}
	}()

	// queue -> WebSocket
	writerDone := make(chan struct{})
	go func() {
		defer close(writerDone)
		for chunk := range queue {
			_ = ws.SetWriteDeadline(time.Now().Add(relayWriteDeadline))
			if err := ws.WriteMessage(websocket.BinaryMessage, chunk); err != nil {
				shutdown()
				return
			}
		}
		// ADB closed: everything read so far is already queued, so this sends
		// the final response before asking for a close.
		_ = ws.WriteControl(
			websocket.CloseMessage,
			websocket.FormatCloseMessage(websocket.CloseNormalClosure, ""),
			time.Now().Add(relayDrainDeadline),
		)
		_ = ws.Close()
	}()

	// WebSocket -> ADB Server
	ws.SetReadLimit(relayMaxPayload)
	for {
		messageType, data, err := ws.ReadMessage()
		if err != nil {
			break
		}
		if messageType != websocket.BinaryMessage {
			continue
		}
		if _, err := adb.Write(data); err != nil {
			break
		}
	}

	shutdown()
	<-writerDone
}
