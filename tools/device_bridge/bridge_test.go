package main

import (
	"crypto/hmac"
	"crypto/sha256"
	"encoding/base64"
	"encoding/json"
	"io"
	"log"
	"net"
	"net/http"
	"net/http/httptest"
	"net/url"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/gorilla/websocket"
)

const testSecret = "TEST_" + "0123456789abcdef0123456789abcdef"

func signToken(t *testing.T, audience, scope, sid, serial string, expiry time.Time) string {
	t.Helper()
	payload := map[string]any{
		"v":          1,
		"aud":        audience,
		"sub":        "key:TEST",
		"serial":     serial,
		"sid":        sid,
		"generation": 1,
		"iat":        time.Now().Unix(),
		"exp":        expiry.Unix(),
	}
	if scope != "" {
		payload["scope"] = scope
	}
	body, err := json.Marshal(payload)
	if err != nil {
		t.Fatalf("marshal token: %v", err)
	}
	encoded := base64.RawURLEncoding.EncodeToString(body)
	mac := hmac.New(sha256.New, []byte(testSecret))
	mac.Write([]byte(encoded))
	return encoded + "." + base64.RawURLEncoding.EncodeToString(mac.Sum(nil))
}

func controlToken(t *testing.T, sid, serial string) string {
	t.Helper()
	return signToken(t, tokenAudience, "", sid, serial, time.Now().Add(time.Minute))
}

func adminToken(t *testing.T) string {
	t.Helper()
	return signToken(t, tokenAdminAudience, adminCloseScope, "", "", time.Now().Add(time.Minute))
}

// startFakeADB echoes bytes back, standing in for the ADB Server.
func startFakeADB(t *testing.T) (string, int) {
	t.Helper()
	listener, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatalf("listen adb: %v", err)
	}
	t.Cleanup(func() { _ = listener.Close() })

	go func() {
		for {
			conn, err := listener.Accept()
			if err != nil {
				return
			}
			go func(c net.Conn) {
				defer c.Close()
				buffer := make([]byte, 32*1024)
				for {
					n, err := c.Read(buffer)
					if n > 0 {
						if _, writeErr := c.Write(buffer[:n]); writeErr != nil {
							return
						}
					}
					if err != nil {
						return
					}
				}
			}(conn)
		}
	}()

	addr := listener.Addr().(*net.TCPAddr)
	return addr.IP.String(), addr.Port
}

func newTestBridge(t *testing.T) (*httptest.Server, config) {
	t.Helper()
	adbHost, adbPort := startFakeADB(t)
	scrcpyPath := filepath.Join(t.TempDir(), "scrcpy-server")
	if err := os.WriteFile(scrcpyPath, []byte("TEST_scrcpy_bytes"), 0o644); err != nil {
		t.Fatalf("write scrcpy: %v", err)
	}

	cfg := config{
		Host:           "127.0.0.1",
		Port:           0,
		Secret:         testSecret,
		ADBHost:        adbHost,
		ADBPort:        adbPort,
		ScrcpyServer:   scrcpyPath,
		AllowedOrigins: map[string]struct{}{"https://erp.example.com": {}},
		LogPath:        filepath.Join(t.TempDir(), "bridge.log"),
	}
	httpServer := httptest.NewServer(newServer(cfg, log.New(io.Discard, "", 0)))
	t.Cleanup(httpServer.Close)
	return httpServer, cfg
}

func wsURL(t *testing.T, serverURL, token string) string {
	t.Helper()
	parsed, err := url.Parse(serverURL)
	if err != nil {
		t.Fatalf("parse server url: %v", err)
	}
	parsed.Scheme = "ws"
	parsed.Path = "/bridge"
	if token != "" {
		parsed.RawQuery = "token=" + url.QueryEscape(token)
	} else {
		parsed.RawQuery = ""
	}
	return parsed.String()
}

func dial(t *testing.T, serverURL, token string, header http.Header) (*websocket.Conn, *http.Response, error) {
	t.Helper()
	if header == nil {
		header = http.Header{"Origin": []string{"https://erp.example.com"}}
	}
	dialer := websocket.Dialer{HandshakeTimeout: 5 * time.Second}
	return dialer.Dial(wsURL(t, serverURL, token), header)
}

func mustDial(t *testing.T, serverURL, token string) *websocket.Conn {
	t.Helper()
	conn, _, err := dial(t, serverURL, token, nil)
	if err != nil {
		t.Fatalf("dial bridge: %v", err)
	}
	t.Cleanup(func() { _ = conn.Close() })
	return conn
}

func echo(t *testing.T, conn *websocket.Conn, payload string) {
	t.Helper()
	if err := conn.SetWriteDeadline(time.Now().Add(5 * time.Second)); err != nil {
		t.Fatalf("write deadline: %v", err)
	}
	if err := conn.WriteMessage(websocket.BinaryMessage, []byte(payload)); err != nil {
		t.Fatalf("write: %v", err)
	}
	if err := conn.SetReadDeadline(time.Now().Add(5 * time.Second)); err != nil {
		t.Fatalf("read deadline: %v", err)
	}
	_, data, err := conn.ReadMessage()
	if err != nil {
		t.Fatalf("read: %v", err)
	}
	if string(data) != payload {
		t.Fatalf("echo = %q, want %q", data, payload)
	}
}

func TestHealthz(t *testing.T) {
	server, _ := newTestBridge(t)
	response, err := http.Get(server.URL + "/healthz")
	if err != nil {
		t.Fatalf("healthz: %v", err)
	}
	defer response.Body.Close()
	if response.StatusCode != http.StatusOK {
		t.Fatalf("status = %d", response.StatusCode)
	}
	body, _ := io.ReadAll(response.Body)
	if !strings.Contains(string(body), `"service":"tts-erp-device-bridge"`) {
		t.Fatalf("body = %s", body)
	}
}

func TestScrcpyServerRequiresToken(t *testing.T) {
	server, _ := newTestBridge(t)

	response, err := http.Get(server.URL + "/scrcpy-server")
	if err != nil {
		t.Fatalf("request: %v", err)
	}
	response.Body.Close()
	if response.StatusCode != http.StatusUnauthorized {
		t.Fatalf("no token status = %d, want 401", response.StatusCode)
	}

	token := controlToken(t, "sid-1", "TESTPHONE")
	request, err := http.NewRequest(http.MethodGet, server.URL+"/scrcpy-server", nil)
	if err != nil {
		t.Fatalf("new request: %v", err)
	}
	request.Header.Set("Authorization", "Bearer "+token)
	response, err = http.DefaultClient.Do(request)
	if err != nil {
		t.Fatalf("request: %v", err)
	}
	defer response.Body.Close()
	body, _ := io.ReadAll(response.Body)
	if response.StatusCode != http.StatusOK || string(body) != "TEST_scrcpy_bytes" {
		t.Fatalf("status=%d body=%q", response.StatusCode, body)
	}
}

func TestBridgeFirstFrameAuthentication(t *testing.T) {
	server, _ := newTestBridge(t)
	conn, _, err := dial(t, server.URL, "", nil)
	if err != nil {
		t.Fatalf("dial bridge without query token: %v", err)
	}
	t.Cleanup(func() { _ = conn.Close() })
	token := controlToken(t, "sid-first-frame", "TESTPHONE")
	if err := conn.WriteJSON(map[string]string{"type": "authenticate", "token": token}); err != nil {
		t.Fatalf("write authentication: %v", err)
	}
	var acknowledgement map[string]string
	if err := conn.ReadJSON(&acknowledgement); err != nil {
		t.Fatalf("read authentication acknowledgement: %v", err)
	}
	if acknowledgement["type"] != "authenticated" {
		t.Fatalf("acknowledgement = %v", acknowledgement)
	}
	echo(t, conn, "first-frame")
	echo(t, conn, strings.Repeat("TEST_large_frame", 1024))
}

func TestBridgeFirstFrameRejectsInvalidToken(t *testing.T) {
	server, _ := newTestBridge(t)
	conn, _, err := dial(t, server.URL, "", nil)
	if err != nil {
		t.Fatalf("dial bridge without query token: %v", err)
	}
	t.Cleanup(func() { _ = conn.Close() })
	if err := conn.WriteJSON(map[string]string{"type": "authenticate", "token": "bad.token"}); err != nil {
		t.Fatalf("write authentication: %v", err)
	}
	if _, _, err := conn.ReadMessage(); err == nil {
		t.Fatal("expected authentication failure close")
	}
}

func TestBridgeRejectsMissingOrigin(t *testing.T) {
	server, _ := newTestBridge(t)
	conn, response, err := dial(t, server.URL, controlToken(t, "sid-no-origin", "TESTPHONE"), http.Header{})
	if conn != nil {
		_ = conn.Close()
	}
	if err == nil {
		t.Fatal("expected handshake failure")
	}
	if response == nil || response.StatusCode != http.StatusForbidden {
		t.Fatalf("response = %v", response)
	}
}

func TestBridgeRejectsInvalidToken(t *testing.T) {
	server, _ := newTestBridge(t)
	conn, response, err := dial(t, server.URL, "bad.token", nil)
	if conn != nil {
		_ = conn.Close()
	}
	if err == nil {
		t.Fatal("expected handshake failure")
	}
	if response == nil || response.StatusCode != http.StatusUnauthorized {
		t.Fatalf("response = %v", response)
	}
}

func TestBridgeRejectsExpiredToken(t *testing.T) {
	server, _ := newTestBridge(t)
	token := signToken(t, tokenAudience, "", "sid-exp", "TESTPHONE", time.Now().Add(-time.Minute))
	conn, response, err := dial(t, server.URL, token, nil)
	if conn != nil {
		_ = conn.Close()
	}
	if err == nil {
		t.Fatal("expected handshake failure")
	}
	if response == nil || response.StatusCode != http.StatusUnauthorized {
		t.Fatalf("response = %v", response)
	}
}

func TestBridgeRejectsForeignOrigin(t *testing.T) {
	server, _ := newTestBridge(t)
	header := http.Header{"Origin": []string{"https://evil.example"}}
	conn, response, err := dial(t, server.URL, controlToken(t, "sid-origin", "TESTPHONE"), header)
	if conn != nil {
		_ = conn.Close()
	}
	if err == nil {
		t.Fatal("expected handshake failure")
	}
	if response == nil || response.StatusCode != http.StatusForbidden {
		t.Fatalf("response = %v", response)
	}
}

func TestBridgeAllowsConfiguredOrigin(t *testing.T) {
	server, _ := newTestBridge(t)
	header := http.Header{"Origin": []string{"https://erp.example.com"}}
	conn, _, err := dial(t, server.URL, controlToken(t, "sid-origin-ok", "TESTPHONE"), header)
	if err != nil {
		t.Fatalf("dial with allowed origin: %v", err)
	}
	t.Cleanup(func() { _ = conn.Close() })
	echo(t, conn, "hello")
}

func TestRelayEcho(t *testing.T) {
	server, _ := newTestBridge(t)
	conn := mustDial(t, server.URL, controlToken(t, "sid-echo", "TESTPHONE"))
	echo(t, conn, "adb-bytes")
}

func TestForceCloseSupersedesOtherSession(t *testing.T) {
	server, _ := newTestBridge(t)
	first := mustDial(t, server.URL, controlToken(t, "sid-first", "TESTPHONE"))
	second := mustDial(t, server.URL, controlToken(t, "sid-second", "TESTPHONE"))
	echo(t, first, "one")
	echo(t, second, "two")

	request, err := http.NewRequest(http.MethodPost, server.URL+"/sessions/close",
		strings.NewReader(`{"serial":"TESTPHONE","exceptSid":"sid-second"}`))
	if err != nil {
		t.Fatalf("request: %v", err)
	}
	request.Header.Set("Authorization", "Bearer "+adminToken(t))
	request.Header.Set("Content-Type", "application/json")
	response, err := http.DefaultClient.Do(request)
	if err != nil {
		t.Fatalf("close request: %v", err)
	}
	defer response.Body.Close()
	body, _ := io.ReadAll(response.Body)
	if response.StatusCode != http.StatusOK || !strings.Contains(string(body), `"closed":1`) {
		t.Fatalf("status=%d body=%s", response.StatusCode, body)
	}

	_ = first.SetReadDeadline(time.Now().Add(5 * time.Second))
	_, _, err = first.ReadMessage()
	closeErr, ok := err.(*websocket.CloseError)
	if !ok || closeErr.Code != 4001 {
		t.Fatalf("first session close = %v, want code 4001", err)
	}

	echo(t, second, "still here")
}

func TestCloseSessionsRequiresAdminToken(t *testing.T) {
	server, _ := newTestBridge(t)
	request, _ := http.NewRequest(http.MethodPost, server.URL+"/sessions/close",
		strings.NewReader(`{"serial":"TESTPHONE","exceptSid":"sid"}`))
	request.Header.Set("Authorization", "Bearer "+controlToken(t, "sid-x", "TESTPHONE"))
	response, err := http.DefaultClient.Do(request)
	if err != nil {
		t.Fatalf("request: %v", err)
	}
	defer response.Body.Close()
	if response.StatusCode != http.StatusUnauthorized {
		t.Fatalf("status = %d, want 401", response.StatusCode)
	}
}

func TestCloseSessionsRejectsOversizedBody(t *testing.T) {
	server, _ := newTestBridge(t)
	payload := `{"serial":"` + strings.Repeat("A", maxCloseBody) + `","exceptSid":"x"}`
	request, _ := http.NewRequest(http.MethodPost, server.URL+"/sessions/close", strings.NewReader(payload))
	request.Header.Set("Authorization", "Bearer "+adminToken(t))
	response, err := http.DefaultClient.Do(request)
	if err != nil {
		t.Fatalf("request: %v", err)
	}
	defer response.Body.Close()
	if response.StatusCode != http.StatusBadRequest {
		t.Fatalf("status = %d, want 400", response.StatusCode)
	}
}

func TestLoadConfigDefaults(t *testing.T) {
	t.Setenv("DEVICE_BRIDGE_SECRET", strings.Repeat("s", 32))
	t.Setenv("DEVICE_BRIDGE_PORT", "")
	t.Setenv("ADB_SERVER_PORT", "")
	cfg, err := loadConfig()
	if err != nil {
		t.Fatalf("loadConfig: %v", err)
	}
	if cfg.Host != defaultListenHost || cfg.Port != defaultListenPort {
		t.Fatalf("listen = %s:%d", cfg.Host, cfg.Port)
	}
	if cfg.ADBHost != defaultADBHost || cfg.ADBPort != defaultADBPort {
		t.Fatalf("adb = %s:%d", cfg.ADBHost, cfg.ADBPort)
	}
	if _, ok := cfg.AllowedOrigins["https://chen.daqiangplatform.com"]; !ok {
		t.Fatalf("origins = %v", cfg.AllowedOrigins)
	}
}

func TestLoadConfigRejectsShortSecret(t *testing.T) {
	t.Setenv("DEVICE_BRIDGE_SECRET", "short")
	if _, err := loadConfig(); err == nil {
		t.Fatal("expected short secret to be rejected")
	}
}

// TestRealADBRelay is an opt-in smoke test against the ADB Server on this
// machine. It is skipped unless TTS_TEST_REAL_ADB=1.
func TestRealADBRelay(t *testing.T) {
	if os.Getenv("TTS_TEST_REAL_ADB") != "1" {
		t.Skip("set TTS_TEST_REAL_ADB=1 to probe the local ADB Server")
	}
	scrcpyPath := filepath.Join(t.TempDir(), "scrcpy-server")
	if err := os.WriteFile(scrcpyPath, []byte("TEST"), 0o644); err != nil {
		t.Fatalf("write scrcpy: %v", err)
	}
	cfg := config{
		Host:           "127.0.0.1",
		Port:           0,
		Secret:         testSecret,
		ADBHost:        "127.0.0.1",
		ADBPort:        5037,
		ScrcpyServer:   scrcpyPath,
		AllowedOrigins: map[string]struct{}{"https://erp.example.com": {}},
		LogPath:        filepath.Join(t.TempDir(), "bridge.log"),
	}
	httpServer := httptest.NewServer(newServer(cfg, log.New(io.Discard, "", 0)))
	t.Cleanup(httpServer.Close)

	conn := mustDial(t, httpServer.URL, controlToken(t, "sid-real", "TESTPHONE"))
	request := []byte("000chost:devices")
	if err := conn.WriteMessage(websocket.BinaryMessage, request); err != nil {
		t.Fatalf("write host:devices: %v", err)
	}
	_ = conn.SetReadDeadline(time.Now().Add(5 * time.Second))
	_, response, err := conn.ReadMessage()
	if err != nil {
		t.Fatalf("read host:devices: %v", err)
	}
	if !strings.Contains(string(response), "OKAY") {
		t.Fatalf("unexpected ADB response: %q", response)
	}
}

// TestBridgeReturns502WhenADBUnavailable verifies the pre-upgrade dial: the
// browser gets a plain 502 instead of an accepted socket that immediately dies.
func TestBridgeReturns502WhenADBUnavailable(t *testing.T) {
	probe, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatalf("reserve port: %v", err)
	}
	port := probe.Addr().(*net.TCPAddr).Port
	_ = probe.Close()

	scrcpyPath := filepath.Join(t.TempDir(), "scrcpy-server")
	if err := os.WriteFile(scrcpyPath, []byte("TEST"), 0o644); err != nil {
		t.Fatalf("write scrcpy: %v", err)
	}
	cfg := config{
		Host:           "127.0.0.1",
		Port:           0,
		Secret:         testSecret,
		ADBHost:        "127.0.0.1",
		ADBPort:        port,
		ScrcpyServer:   scrcpyPath,
		AllowedOrigins: map[string]struct{}{"https://erp.example.com": {}},
		LogPath:        filepath.Join(t.TempDir(), "bridge.log"),
	}
	httpServer := httptest.NewServer(newServer(cfg, log.New(io.Discard, "", 0)))
	t.Cleanup(httpServer.Close)

	conn, response, err := dial(t, httpServer.URL, controlToken(t, "sid-no-adb", "TESTPHONE"), nil)
	if conn != nil {
		_ = conn.Close()
	}
	if err == nil {
		t.Fatal("expected handshake failure when the ADB Server is down")
	}
	if response == nil || response.StatusCode != http.StatusBadGateway {
		t.Fatalf("response = %v, want 502", response)
	}
}
