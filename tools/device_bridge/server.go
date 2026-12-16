package main

import (
	"encoding/json"
	"errors"
	"io"
	"log"
	"net"
	"net/http"
	"os"
	"strconv"
	"time"

	"github.com/gorilla/websocket"
)

const (
	maxCloseBody    = 8192
	adbDialAttempts = 3
	adbDialTimeout  = 2 * time.Second
	adbDialBackoff  = 200 * time.Millisecond
)

type server struct {
	cfg      config
	logger   *log.Logger
	registry *sessionRegistry
	upgrader websocket.Upgrader
	dialer   net.Dialer
}

func newServer(cfg config, logger *log.Logger) *server {
	return &server{
		cfg:      cfg,
		logger:   logger,
		registry: newSessionRegistry(),
		upgrader: websocket.Upgrader{
			ReadBufferSize:  32 * 1024,
			WriteBufferSize: 32 * 1024,
			// Origin is checked explicitly before dialing ADB so a rejected
			// browser does not create an ADB connection.
			CheckOrigin: func(*http.Request) bool { return true },
		},
		dialer: net.Dialer{Timeout: adbDialTimeout, KeepAlive: 30 * time.Second},
	}
}

func (s *server) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	s.applyCORS(w, r)

	if r.Method == http.MethodOptions {
		w.WriteHeader(http.StatusNoContent)
		return
	}

	switch {
	case r.Method == http.MethodGet && r.URL.Path == "/healthz":
		writeJSON(w, http.StatusOK, map[string]string{
			"status":  "ok",
			"service": "tts-erp-device-bridge",
		})
	case r.Method == http.MethodGet && r.URL.Path == "/scrcpy-server":
		s.handleScrcpyServer(w, r)
	case r.Method == http.MethodPost && r.URL.Path == "/sessions/close":
		s.handleCloseSessions(w, r)
	case r.Method == http.MethodGet && r.URL.Path == "/bridge":
		s.handleBridge(w, r)
	default:
		w.WriteHeader(http.StatusNotFound)
	}
}

func (s *server) handleScrcpyServer(w http.ResponseWriter, r *http.Request) {
	if _, ok := verifyToken(s.cfg.Secret, tokenFrom(r), tokenAudience, "", time.Now()); !ok {
		http.Error(w, "Unauthorized", http.StatusUnauthorized)
		return
	}
	data, err := os.ReadFile(s.cfg.ScrcpyServer)
	if err != nil {
		http.Error(w, "scrcpy server binary is not installed", http.StatusServiceUnavailable)
		return
	}
	w.Header().Set("Content-Type", "application/octet-stream")
	w.Header().Set("Content-Length", strconv.Itoa(len(data)))
	w.Header().Set("Cache-Control", "no-store")
	w.WriteHeader(http.StatusOK)
	_, _ = w.Write(data)
}

func (s *server) handleCloseSessions(w http.ResponseWriter, r *http.Request) {
	if _, ok := verifyToken(s.cfg.Secret, bearerToken(r), tokenAdminAudience, adminCloseScope, time.Now()); !ok {
		http.Error(w, "Unauthorized", http.StatusUnauthorized)
		return
	}

	body, err := readLimitedJSON(r, maxCloseBody)
	if err != nil {
		http.Error(w, "Bad Request", http.StatusBadRequest)
		return
	}
	serial, serialOK := body["serial"].(string)
	exceptSid, exceptOK := body["exceptSid"].(string)
	if !serialOK || !exceptOK {
		http.Error(w, "Bad Request", http.StatusBadRequest)
		return
	}

	closed := s.registry.closeSessions(serial, exceptSid)
	s.logger.Printf("sessions/close serial=%s closed=%d", serial, closed)
	writeJSON(w, http.StatusOK, map[string]int{"closed": closed})
}

func (s *server) handleBridge(w http.ResponseWriter, r *http.Request) {
	origin := r.Header.Get("Origin")
	if _, ok := s.cfg.AllowedOrigins[origin]; !ok {
		http.Error(w, "Forbidden", http.StatusForbidden)
		return
	}

	rawToken := tokenFrom(r)
	if rawToken == "" {
		s.handleBridgeFirstFrame(w, r)
		return
	}
	payload, ok := verifyToken(s.cfg.Secret, rawToken, tokenAudience, "", time.Now())
	if !ok {
		http.Error(w, "Unauthorized", http.StatusUnauthorized)
		return
	}

	adb, err := s.dialADB()
	if err != nil {
		s.logger.Printf("adb connect failed after %d attempts: %v", adbDialAttempts, err)
		http.Error(w, "Bad Gateway", http.StatusBadGateway)
		return
	}
	ws, err := s.upgrader.Upgrade(w, r, nil)
	if err != nil {
		_ = adb.Close()
		return
	}
	s.relayAuthenticated(ws, adb, payload)
}

func (s *server) handleBridgeFirstFrame(w http.ResponseWriter, r *http.Request) {
	ws, err := s.upgrader.Upgrade(w, r, nil)
	if err != nil {
		return
	}
	ws.SetReadLimit(4096)
	_ = ws.SetReadDeadline(time.Now().Add(5 * time.Second))
	var authentication struct {
		Type  string `json:"type"`
		Token string `json:"token"`
	}
	if err := ws.ReadJSON(&authentication); err != nil || authentication.Type != "authenticate" {
		_ = ws.WriteControl(websocket.CloseMessage,
			websocket.FormatCloseMessage(4003, "authentication required"), time.Now().Add(time.Second))
		_ = ws.Close()
		return
	}
	payload, ok := verifyToken(s.cfg.Secret, authentication.Token, tokenAudience, "", time.Now())
	if !ok {
		_ = ws.WriteControl(websocket.CloseMessage,
			websocket.FormatCloseMessage(4003, "authentication failed"), time.Now().Add(time.Second))
		_ = ws.Close()
		return
	}
	_ = ws.SetReadDeadline(time.Time{})
	adb, err := s.dialADB()
	if err != nil {
		_ = ws.WriteControl(websocket.CloseMessage,
			websocket.FormatCloseMessage(websocket.CloseInternalServerErr, "adb unavailable"), time.Now().Add(time.Second))
		_ = ws.Close()
		return
	}
	if err := ws.WriteJSON(map[string]string{"type": "authenticated"}); err != nil {
		_ = adb.Close()
		_ = ws.Close()
		return
	}
	s.relayAuthenticated(ws, adb, payload)
}

func (s *server) relayAuthenticated(ws *websocket.Conn, adb net.Conn, payload *tokenPayload) {
	sid := payload.Sid
	serial := payload.Serial
	s.registry.add(sid, serial, ws)
	defer s.registry.remove(sid, ws)

	s.logger.Printf("bridge session connected sid=%s serial=%s", sid, serial)
	relay(ws, adb)
	s.logger.Printf("bridge session closed sid=%s serial=%s", sid, serial)
}

func (s *server) dialADB() (net.Conn, error) {
	address := net.JoinHostPort(s.cfg.ADBHost, strconv.Itoa(s.cfg.ADBPort))
	var lastErr error
	for attempt := 1; attempt <= adbDialAttempts; attempt++ {
		conn, err := s.dialer.Dial("tcp", address)
		if err == nil {
			return conn, nil
		}
		lastErr = err
		if attempt < adbDialAttempts {
			s.logger.Printf("adb connect attempt %d/%d failed: %v", attempt, adbDialAttempts, err)
			time.Sleep(adbDialBackoff)
		}
	}
	return nil, lastErr
}

func (s *server) applyCORS(w http.ResponseWriter, r *http.Request) {
	if origin := r.Header.Get("Origin"); origin != "" {
		if _, ok := s.cfg.AllowedOrigins[origin]; ok {
			w.Header().Set("Access-Control-Allow-Origin", origin)
		}
	}
	w.Header().Set("Vary", "Origin")
	w.Header().Set("Access-Control-Allow-Headers", "Authorization, Content-Type")
	w.Header().Set("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
}

func writeJSON(w http.ResponseWriter, status int, value any) {
	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(status)
	_ = json.NewEncoder(w).Encode(value)
}

func readLimitedJSON(r *http.Request, limit int64) (map[string]any, error) {
	reader := io.LimitReader(r.Body, limit+1)
	raw, err := io.ReadAll(reader)
	if err != nil || int64(len(raw)) > limit {
		return nil, errors.New("body too large or unreadable")
	}
	var body map[string]any
	if err := json.Unmarshal(raw, &body); err != nil {
		return nil, err
	}
	return body, nil
}
