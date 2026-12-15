package enroll

import (
	"context"
	"crypto/rand"
	"crypto/sha256"
	"encoding/base64"
	"encoding/hex"
	"errors"
	"fmt"
	"github.com/brakchen/tts-erp/tools/device_bridge/internal/credential"
	"github.com/brakchen/tts-erp/tools/device_bridge/internal/erp"
	"net/http"
	"os"
	"regexp"
	"runtime"
	"time"
)

// Overridden with the package version by the release builder.
var Version = "2.0.11"

const file = "identity.dat"

var ErrUnpaired = errors.New("UNPAIRED")
var ErrRepair = errors.New("PAIR_AGAIN")
var ErrInvalid = errors.New("INVALID_IDENTITY_RESPONSE")

type identity struct {
	PendingShops                                                                                    []int64
	Base, Installation, Token, RequestID, Code, AgentID, DisplayName, Next, RotateID, SignupVersion string
	Repair                                                                                          bool
	Expires, Staged                                                                                 time.Time
}
type Manager struct {
	dir        string
	http       *http.Client
	id         identity
	Epoch      int64
	bootID     string
	RetryAfter time.Duration
}

func New(dir string, h *http.Client) *Manager { return &Manager{dir: dir, http: h, bootID: ID()} }
func ID() string {
	var b [16]byte
	rand.Read(b[:])
	b[6] = (b[6] & 15) | 64
	b[8] = (b[8] & 63) | 128
	return fmt.Sprintf("%x-%x-%x-%x-%x", b[:4], b[4:6], b[6:8], b[8:10], b[10:])
}
func token() string {
	var b [32]byte
	rand.Read(b[:])
	return base64.RawURLEncoding.EncodeToString(b[:])
}
func Hash(t string) string {
	h := sha256.Sum256([]byte("device-agent:v1:" + t))
	return hex.EncodeToString(h[:])
}

var uuid = regexp.MustCompile("^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
var codePattern = regexp.MustCompile("^[A-Za-z0-9_-]{32}$")

func (m *Manager) AgentID() string { return m.id.AgentID }
func (m *Manager) Base() string    { return m.id.Base }
func (m *Manager) save(id identity) error {
	if err := credential.Save(m.dir, file, id); err != nil {
		return err
	}
	m.id = id
	return nil
}
func (m *Manager) Pair(ctx context.Context, base, code string) error {
	if err := m.Stage(base, code); err != nil {
		return err
	}
	return m.Resume(ctx)
}
func (m *Manager) Stage(base, code string) error {
	if !erp.ValidBase(base) || !codePattern.MatchString(code) {
		return errors.New("INVALID_PAIRING")
	}
	var old identity
	err := credential.Load(m.dir, file, &old)
	if err == nil {
		if old.Code == code && old.Base == base {
			return nil
		}
		if old.AgentID != "" && !old.Repair {
			return errors.New("ALREADY_PAIRED")
		}
	} else if !errors.Is(err, os.ErrNotExist) {
		return err
	}
	if err := m.save(identity{Base: base, Installation: ID(), Token: token(), RequestID: ID(), Code: code, SignupVersion: Version}); err != nil {
		return err
	}
	return nil
}
func (m *Manager) Resume(ctx context.Context) error {
	var id identity
	err := credential.Load(m.dir, file, &id)
	if errors.Is(err, os.ErrNotExist) {
		return ErrUnpaired
	}
	if err != nil {
		return err
	}
	if !uuid.MatchString(id.Installation) || !erp.ValidBase(id.Base) || len(id.Token) != 43 {
		return credential.ErrDecode
	}
	m.id = id
	if id.Repair {
		return ErrRepair
	}
	if id.AgentID == "" {
		if !codePattern.MatchString(id.Code) {
			return ErrUnpaired
		}
		var reply struct {
			AgentID, DisplayName string
			CredentialExpiresAt  time.Time
		}
		r, err := erp.Do(ctx, m.http, id.Base, "/enroll", "", "", map[string]string{"code": id.Code, "requestId": id.RequestID, "installationId": id.Installation, "os": runtime.GOOS, "agentVersion": id.SignupVersion, "tokenHash": Hash(id.Token)}, &reply)
		m.RetryAfter = r.RetryAfter
		if r.Status == 401 || r.Status == 403 {
			return m.Disable()
		}
		if err != nil {
			return err
		}
		if r.Status != 201 || !uuid.MatchString(reply.AgentID) || reply.DisplayName == "" || reply.CredentialExpiresAt.IsZero() {
			return ErrInvalid
		}
		id.AgentID = reply.AgentID
		id.Code = ""
		id.DisplayName = reply.DisplayName
		id.Expires = reply.CredentialExpiresAt
		return m.save(id)
	}
	if !uuid.MatchString(id.AgentID) || id.Expires.IsZero() {
		return credential.ErrDecode
	}
	if id.Next != "" {
		return m.Rotate(ctx)
	}
	return nil
}
func (m *Manager) Disable() error {
	id := m.id
	id.Repair = true
	id.Code = ""
	if err := m.save(id); err != nil {
		return err
	}
	return ErrRepair
}
func (m *Manager) Do(ctx context.Context, endpoint, etag string, body, out any) (erp.Result, error) {
	if m.id.Repair || m.id.AgentID == "" {
		return erp.Result{}, ErrUnpaired
	}
	r, err := erp.Do(ctx, m.http, m.id.Base, endpoint, m.id.Token, etag, body, out)
	m.RetryAfter = r.RetryAfter
	return r, err
}
func (m *Manager) Boot(ctx context.Context) error {
	var reply struct {
		Epoch      int64
		ServerTime time.Time
	}
	r, err := m.Do(ctx, "/me/boots", "", map[string]string{"requestId": m.bootID, "installationId": m.id.Installation}, &reply)
	if r.Status == 401 || r.Status == 403 {
		return m.Disable()
	}
	if err != nil {
		return err
	}
	if r.Status != 200 || reply.Epoch <= 0 || reply.ServerTime.IsZero() {
		return ErrInvalid
	}
	// A replayed boot body carries the original timestamp. HTTPS Date is fresh.
	clock := reply.ServerTime
	if !r.ServerDate.IsZero() {
		clock = r.ServerDate
	}
	if d := time.Since(clock); d > 5*time.Minute || d < -5*time.Minute {
		return errors.New("CHECK_CLOCK")
	}
	m.Epoch = reply.Epoch
	return nil
}
func (m *Manager) PendingSignup() bool { return m.id.AgentID == "" && m.id.Code != "" }
func (m *Manager) Due() bool           { return m.id.Next != "" || time.Until(m.id.Expires) <= 7*24*time.Hour }
func (m *Manager) Rotate(ctx context.Context) error {
	id := m.id
	if id.Next != "" {
		r, err := erp.Do(ctx, m.http, id.Base, "/me/config", id.Next, "", nil, nil)
		m.RetryAfter = r.RetryAfter
		if r.Status == 403 {
			return m.Disable()
		}
		if (err == nil && r.Status == 200) || (r.Status == 404 && r.Code == "POLICY_UNAVAILABLE") {
			return m.promote(id.Staged.Add(90 * 24 * time.Hour))
		}
		if r.Status != 401 {
			if err != nil {
				return err
			}
			return ErrInvalid
		}
	} else {
		id.Next = token()
		id.RotateID = ID()
		id.Staged = time.Now().UTC()
		if err := m.save(id); err != nil {
			return err
		}
	}
	var reply struct{ CredentialExpiresAt time.Time }
	r, err := m.Do(ctx, "/me/credentials/rotate", "", map[string]string{"requestId": id.RotateID, "newTokenHash": Hash(id.Next)}, &reply)
	if r.Status == 403 || r.Status == 401 {
		return m.Disable()
	}
	if err != nil {
		return err
	}
	if r.Status != 200 || reply.CredentialExpiresAt.IsZero() {
		return ErrInvalid
	}
	return m.promote(reply.CredentialExpiresAt)
}
func (m *Manager) promote(expiry time.Time) error {
	id := m.id
	id.Token = id.Next
	id.Next = ""
	id.RotateID = ""
	id.Expires = expiry
	return m.save(id)
}

// ChannelAuthorization snapshots the current identity for one channel lifecycle.
// Rotation cancels that lifecycle before replacing the credential.
func (m *Manager) ChannelAuthorization() func() string {
	value := "Bearer " + m.id.Token
	return func() string { return value }
}
