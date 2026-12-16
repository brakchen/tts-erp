package enroll

import (
	"context"
	"errors"
	"github.com/brakchen/tts-erp/tools/device_bridge/internal/credential"
	"github.com/brakchen/tts-erp/tools/device_bridge/internal/erp"
	"net/http"
	"os"
	"runtime"

	"strings"
	"time"
)

func exchange(ctx context.Context, h *http.Client, base, key string, body, out any) error {
	key = strings.TrimSpace(key)
	if !erp.ValidBase(base) || key == "" || len(key) > 2048 || strings.ContainsAny(key, " \r\n\t") {
		return errors.New("INVALID_TOKEN_INPUT")
	}
	r, e := erp.Do(ctx, h, base, "/register", key, "", body, out)
	switch r.Status {
	case 401:
		return errors.New("ERP_TOKEN_INVALID")
	case 403:
		if r.Code == "SHOP_DENIED" {
			return errors.New("SHOP_DENIED")
		}
		return errors.New("READWRITE_TOKEN_REQUIRED")
	case 404:
		return errors.New("REGISTRATION_UNAVAILABLE")
	case 409:
		return errors.New("REGISTRATION_CONFLICT")
	case 429:
		return errors.New("ERP_RATE_LIMIT")
	}
	if e != nil {
		return e
	}
	if r.Status != http.StatusCreated {
		return ErrInvalid
	}
	return nil
}

// Only the device secret and replay identifiers enter the protected store.
func (m *Manager) Register(ctx context.Context, base, key, name string) error {
	name = strings.TrimSpace(name)
	if !erp.ValidBase(base) || name == "" || len([]rune(name)) > 64 {
		return errors.New("INVALID_PAIRING")
	}
	var id identity
	err := credential.Load(m.dir, file, &id)
	if err != nil && !errors.Is(err, os.ErrNotExist) {
		return err
	}
	if id.AgentID != "" && !id.Repair {
		return errors.New("ALREADY_PAIRED")
	}
	if id.Base != base || id.DisplayName != name || id.Repair || id.Code != "" {
		id = identity{Base: base, Installation: ID(), RequestID: ID(), Token: token(), DisplayName: name, SignupVersion: Version}
		if err = m.save(id); err != nil {
			return err
		}
	}
	var reply struct {
		AgentID, DisplayName string
		CredentialExpiresAt  time.Time
	}
	err = exchange(ctx, m.http, base, key, map[string]any{"requestId": id.RequestID, "installationId": id.Installation, "displayName": name, "os": runtime.GOOS, "agentVersion": id.SignupVersion, "tokenHash": Hash(id.Token)}, &reply)
	if err != nil {
		return err
	}
	if !uuid.MatchString(reply.AgentID) || reply.DisplayName != name || reply.CredentialExpiresAt.IsZero() {
		return ErrInvalid
	}
	id.AgentID = reply.AgentID
	id.Expires = reply.CredentialExpiresAt
	return m.save(id)
}
