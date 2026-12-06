package main

import (
	"crypto/hmac"
	"crypto/sha256"
	"encoding/base64"
	"encoding/json"
	"net/http"
	"strings"
	"time"
)

const (
	tokenAudience      = "tts-erp-device-bridge"
	tokenAdminAudience = "tts-erp-device-bridge-admin"
	adminCloseScope    = "close-session"
)

type tokenPayload struct {
	V          float64 `json:"v"`
	Aud        string  `json:"aud"`
	Sub        string  `json:"sub"`
	Serial     string  `json:"serial"`
	Sid        string  `json:"sid"`
	Scope      string  `json:"scope"`
	Generation float64 `json:"generation"`
	Iat        float64 `json:"iat"`
	Exp        float64 `json:"exp"`
}

// verifyToken validates the HMAC-SHA256 signature, the token version, the
// audience, the optional admin scope and the expiry. It is the Go equivalent
// of decodeSignedToken()/verifyToken()/verifyAdminToken() in the Node bridge.
func verifyToken(secret, raw, audience, scope string, now time.Time) (*tokenPayload, bool) {
	if raw == "" {
		return nil, false
	}
	parts := strings.Split(raw, ".")
	if len(parts) != 2 {
		return nil, false
	}

	mac := hmac.New(sha256.New, []byte(secret))
	mac.Write([]byte(parts[0]))
	expected := mac.Sum(nil)
	actual, err := decodeBase64URL(parts[1])
	if err != nil || !hmac.Equal(actual, expected) {
		return nil, false
	}

	body, err := decodeBase64URL(parts[0])
	if err != nil {
		return nil, false
	}
	var payload tokenPayload
	if err := json.Unmarshal(body, &payload); err != nil {
		return nil, false
	}
	if payload.V != 1 || payload.Aud != audience {
		return nil, false
	}
	if scope != "" && payload.Scope != scope {
		return nil, false
	}
	if payload.Exp <= float64(now.Unix()) {
		return nil, false
	}
	return &payload, true
}

func decodeBase64URL(value string) ([]byte, error) {
	return base64.RawURLEncoding.DecodeString(strings.TrimRight(value, "="))
}

// tokenFrom accepts the token as a query parameter (browser WebSocket and
// scrcpy-server download) or as a Bearer header.
func tokenFrom(r *http.Request) string {
	if token := r.URL.Query().Get("token"); token != "" {
		return token
	}
	if header := r.Header.Get("Authorization"); strings.HasPrefix(header, "Bearer ") {
		return strings.TrimPrefix(header, "Bearer ")
	}
	return ""
}

func bearerToken(r *http.Request) string {
	header := r.Header.Get("Authorization")
	if strings.HasPrefix(header, "Bearer ") {
		return strings.TrimPrefix(header, "Bearer ")
	}
	return ""
}
