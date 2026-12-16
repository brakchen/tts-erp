package main

import (
	"encoding/hex"
	"testing"
)

func TestLabFrame(t *testing.T) {
	for _, v := range []struct {
		raw, codec string
		valid      bool
	}{
		{"010000000000000000000000016742e01e0000000168", "avc1.42e01e", true},
		{"0200000000000000010000000165", "", true},
		{"0300000000000000020000000141", "", true},
		{"020000", "", false},
		{"0280000000000000010000000165", "", false},
		{"0200000000000000010000000141", "", false},
	} {
		b, _ := hex.DecodeString(v.raw)
		c, ok := labFrame("TESTPHONE01", "TESTPHONE01", b)
		if ok != v.valid || c != v.codec {
			t.Fatal(v)
		}
		for _, source := range []string{"", "TESTPHONE02"} {
			if _, ok := labFrame("TESTPHONE01", source, b); ok {
				t.Fatal(source)
			}
		}
	}
}

// Synthetic four-byte Annex B start codes only. No decoder or live transport.
func labFrame(target, source string, b []byte) (string, bool) {
	if target == "" || source != target || len(b) < 14 || b[1] >= 128 || string(b[9:13]) != "\x00\x00\x00\x01" {
		return "", false
	}
	nal := b[13] & 31
	switch b[0] {
	case 1:
		if nal == 7 && len(b) >= 22 && string(b[17:21]) == "\x00\x00\x00\x01" && b[21]&31 == 8 {
			return "avc1." + hex.EncodeToString(b[14:17]), true
		}
	case 2:
		return "", nal == 5
	case 3:
		return "", nal == 1
	}
	return "", false
}
