package agentconfig

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"github.com/brakchen/tts-erp/tools/device_bridge/internal/erp"
	"time"
)

const Key = "device.agent.v1"

type Policy struct {
	PresenceSeconds int  `json:"presenceSeconds"`
	PollSeconds     int  `json:"pollSeconds"`
	RemoteAllowed   bool `json:"remoteAllowed"`
}
type Revision struct {
	Version int64  `json:"version"`
	Payload Policy `json:"payload"`
}

func Decode(item []byte) (Revision, error) {
	var raw struct {
		Version int64 `json:"version"`
		Payload struct {
			PresenceSeconds int   `json:"presenceSeconds"`
			PollSeconds     int   `json:"pollSeconds"`
			RemoteAllowed   *bool `json:"remoteAllowed"`
		} `json:"payload"`
	}
	dec := json.NewDecoder(bytes.NewReader(item))
	dec.DisallowUnknownFields()
	if dec.Decode(&raw) != nil || raw.Version < 1 || raw.Payload.PresenceSeconds < 10 || raw.Payload.PresenceSeconds > 30 || raw.Payload.PollSeconds < 30 || raw.Payload.PollSeconds > 600 || raw.Payload.RemoteAllowed == nil {
		return Revision{}, errors.New("invalid device policy")
	}
	rev := Revision{raw.Version, Policy{raw.Payload.PresenceSeconds, raw.Payload.PollSeconds, *raw.Payload.RemoteAllowed}}

	return rev, nil
}

type Request func(context.Context, string, string, any, any) (erp.Result, error)
type Apply func(Revision, string) error
type Poller struct {
	Do        Request
	Current   Revision
	ETag      string
	Candidate int64
}

func (p *Poller) Pull(ctx context.Context, apply Apply) (erp.Result, error) {
	p.Candidate = 0
	if p.Current.Version == 0 {
		p.ETag = ""
	}
	for attempt := 0; attempt < 2; attempt++ {
		var envelope struct{ Items map[string]json.RawMessage }
		result, err := p.Do(ctx, "/me/config", p.ETag, nil, &envelope)
		if result.Status == 304 {
			if err == nil && p.ETag != "" && p.Current.Version > 0 && result.ETag == p.ETag {
				return result, nil
			}
			p.ETag = ""
			continue
		}
		if result.Status == 401 || result.Status == 403 || result.Status == 404 {
			p.ETag = ""
		}
		if err != nil {
			return result, err
		}
		if result.Status != 200 || result.ETag == "" {
			return result, errors.New("CONFIG_HEADERS")
		}
		item := envelope.Items[Key]
		var version struct{ Version int64 }
		if json.Unmarshal(item, &version) == nil {
			p.Candidate = version.Version
		}
		rev, err := Decode(item)
		if err != nil {
			return result, err
		}
		if rev.Version < p.Current.Version || rev.Version == p.Current.Version && rev != p.Current {
			return result, errors.New("REVISION_CONFLICT")
		}
		if rev != p.Current {
			if apply == nil {
				return result, errors.New("APPLY_UNAVAILABLE")
			}
			if err := apply(rev, result.ETag); err != nil {
				return result, err
			}
			p.Current = rev
		}
		p.ETag = result.ETag
		return result, nil
	}
	return erp.Result{}, errors.New("CONFIG_UNEXPECTED_304")
}

// Worker is stepped by the service loop. Every hint shares one pending slot.
type Worker struct {
	Poller
	Wake        chan struct{}
	Next, Retry time.Time
	Failures    int
}

func NewWorker(do Request) *Worker {
	return &Worker{Poller: Poller{Do: do}, Wake: make(chan struct{}, 1)}
}
func (w *Worker) Trigger() {
	select {
	case w.Wake <- struct{}{}:
	default:
	}
}
func (w *Worker) Due(now time.Time) bool {
	if now.Before(w.Retry) {
		return false
	}
	select {
	case <-w.Wake:
		return true
	default:
		return !now.Before(w.Next)
	}
}
func (w *Worker) Step(ctx context.Context, now time.Time, apply Apply, backoff func(int) time.Duration) (erp.Result, error) {
	result, err := w.Pull(ctx, apply)
	if err != nil {
		w.Retry = now.Add(max(result.RetryAfter, backoff(w.Failures)))
		w.Failures++
		w.Next = w.Retry
		return result, err
	}
	w.Failures = 0
	w.Retry = time.Time{}
	w.Next = now.Add(time.Duration(w.Current.Payload.PollSeconds) * time.Second)
	return result, nil
}
