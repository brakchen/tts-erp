package channel

import (
	"testing"
	"time"
)

func TestServerClock(t *testing.T) {
	for _, skew := range []time.Duration{-3 * time.Second, 3 * time.Second} {
		now := time.Now()
		c := Client{helloAt: now, serverTime: now.Add(skew)}
		if got := c.deadline(c.serverTime.Add(90 * time.Second)).Sub(now); got != 90*time.Second {
			t.Fatal(got)
		}
		if c.deadline(c.serverTime.Add(-time.Second)).After(now) {
			t.Fatal("expired")
		}
	}
}
