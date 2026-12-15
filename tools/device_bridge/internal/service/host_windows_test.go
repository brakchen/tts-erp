package service

import (
	"context"
	"errors"
	"golang.org/x/sys/windows/svc"
	"testing"
	"time"
)

func TestSCM(t *testing.T) {
	for _, cmd := range []svc.Cmd{svc.Stop, svc.Shutdown} {
		req := make(chan svc.ChangeRequest, 1)
		status := make(chan svc.Status, 4)
		req <- svc.ChangeRequest{Cmd: cmd}
		h := handler{run: func(ctx context.Context) error { <-ctx.Done(); return ctx.Err() }, timeout: time.Second}
		_, code := h.Execute(nil, req, status)
		if code != 0 {
			t.Fatal(code)
		}
		for _, want := range []svc.State{svc.StartPending, svc.Running, svc.StopPending} {
			if (<-status).State != want {
				t.Fatal(want)
			}
		}
	}
	h := handler{run: func(context.Context) error { return errors.New("failure") }, timeout: time.Second}
	if _, code := h.Execute(nil, nil, make(chan svc.Status, 4)); code == 0 {
		t.Fatal("crash concealed")
	}
}
