package service

import (
	"context"
	"errors"
	"golang.org/x/sys/windows/svc"
	"time"
)

type handler struct {
	run     func(context.Context) error
	timeout time.Duration
}

func (h handler) Execute(_ []string, requests <-chan svc.ChangeRequest, status chan<- svc.Status) (bool, uint32) {
	status <- svc.Status{State: svc.StartPending, WaitHint: 10000}
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	done := make(chan error, 1)
	go func() { done <- h.run(ctx) }()
	running := svc.Status{State: svc.Running, Accepts: svc.AcceptStop | svc.AcceptShutdown}
	status <- running
	for {
		select {
		case <-done:
			return true, 1
		case request, ok := <-requests:
			if !ok {
				return true, 1
			}
			switch request.Cmd {
			case svc.Interrogate:
				status <- running
			case svc.Stop, svc.Shutdown:
				status <- svc.Status{State: svc.StopPending, WaitHint: uint32(h.timeout.Milliseconds())}
				cancel()
				select {
				case err := <-done:
					if err != nil && !errors.Is(err, context.Canceled) {
						return true, 1
					}
					return false, 0
				case <-time.After(h.timeout):
					return true, 2
				}
			}
		}
	}
}
func Dispatch(run func(context.Context) error) (bool, error) {
	service, err := svc.IsWindowsService()
	if err != nil || !service {
		return false, err
	}
	return true, svc.Run("TtsDeviceAgent", handler{run: run, timeout: 15 * time.Second})
}
