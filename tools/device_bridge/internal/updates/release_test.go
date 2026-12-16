package updates

import (
	"archive/zip"
	"bytes"
	"crypto"
	"crypto/rand"
	"crypto/rsa"
	"crypto/sha256"
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func TestRelease(t *testing.T) {
	key, _ := rsa.GenerateKey(rand.Reader, 2048)
	m := Metadata{"TtsDeviceAgent", "windows-amd64", "stable", "2.0.18", strings.Repeat("a", 64), 1, 200000018, 10, 1, 10}
	e := Envelope{}
	e.Body, _ = json.Marshal(m)
	digest := sha256.Sum256(e.Body)
	e.Signature, _ = rsa.SignPKCS1v15(rand.Reader, key, crypto.SHA256, digest[:])
	if _, err := e.verify(&key.PublicKey, "2.0.17", 5); err != nil {
		t.Fatal(err)
	}
	if _, err := e.verify(&key.PublicKey, "2.0.18", 5); err == nil {
		t.Fatal("rollback")
	}
	if _, err := e.verify(&key.PublicKey, "2.0.17", 10); err == nil {
		t.Fatal("expired")
	}
	e.Body[5] ^= 1
	if _, err := e.verify(&key.PublicKey, "2.0.17", 5); err == nil {
		t.Fatal("tampering")
	}
	for _, n := range []string{"../agent.exe", "DEVELOPMENT", "x:ads", "dir/../x"} {
		var buf bytes.Buffer
		z := zip.NewWriter(&buf)
		w, _ := z.Create(n)
		w.Write([]byte("invalid"))
		z.Close()
		m.Size = int64(buf.Len())
		m.SHA256 = fmt.Sprintf("%x", sha256.Sum256(buf.Bytes()))
		if m.Extract(buf.Bytes(), filepath.Join(t.TempDir(), "target")) == nil {
			t.Fatal(n)
		}
	}
}
func TestBuiltPackage(t *testing.T) {
	path := os.Getenv("AGENT_SIGNED_MANIFEST")
	if path == "" {
		t.Skip("optional local release check")
	}
	raw, err := os.ReadFile(path)
	if err != nil {
		t.Fatal(err)
	}
	var e Envelope
	if err = json.Unmarshal(raw, &e); err != nil {
		t.Fatal(err)
	}
	m, err := e.Verify("2.0.17")
	if err != nil {
		t.Fatal(err)
	}
	b, err := os.ReadFile(filepath.Join(filepath.Dir(path), "tts-device-agent-"+m.Version+"-win-x64.zip"))
	if err != nil {
		t.Fatal(err)
	}
	if err = m.Extract(b, filepath.Join(t.TempDir(), "version")); err != nil {
		t.Fatal(err)
	}
	b[0] ^= 1
	if m.Valid(b) {
		t.Fatal("corrupted archive accepted")
	}
}

func TestInterruptedSwitch(t *testing.T) {
	root := t.TempDir()
	j := Journal{ID: "attempt", Previous: filepath.Join(root, "versions", "previous"), Target: filepath.Join(root, "versions", "new"), Sequence: 200000018}
	for _, powerLoss := range []bool{false, true} {
		var calls []string
		activate := func(dir string, base Journal) bool {
			calls = append(calls, dir)
			return dir == j.Previous
		}
		if powerLoss {
			if j.Save(root) != nil {
				t.Fatal("write failed")
			}
			restart, err := Read(root)
			if err != nil || restart.Result != "" {
				t.Fatal("missing pending journal")
			}
			restart.Recover(root, activate)
		} else {
			j.Switch(root, activate)
		}
		result, err := Read(root)
		if err != nil || result.Result != "已回退" || result.Sequence != j.Sequence || calls[len(calls)-1] != j.Previous {
			t.Fatal(result)
		}
	}
	j.Switch(root, func(dir string, base Journal) bool { return dir == j.Target })
	if result, err := Read(root); err != nil || result.Result != "已更新" {
		t.Fatal(result)
	}
}
