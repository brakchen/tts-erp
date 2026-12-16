// Package updates verifies the offline publisher independently at both trust boundaries.
package updates

import (
	"archive/zip"
	"bytes"
	"crypto"
	"crypto/rsa"
	"crypto/sha256"
	"crypto/x509"
	_ "embed"
	"encoding/base64"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"regexp"
	"strconv"
	"strings"
	"time"
)

//go:embed publisher.b64
var publisher string
var invalid = errors.New("更新包签名、版本或内容无效")

type Envelope struct{ Body, Signature []byte }
type Metadata struct {
	Product, Platform, Channel, Version, SHA256 string
	Protocol, Sequence, Size, Issued, Expires   int64
}

func Sequence(v string) int64 {
	var n int64
	parts := strings.Split(v, ".")
	if len(parts) != 3 {
		return 0
	}
	for _, p := range parts {
		i, e := strconv.ParseUint(p, 10, 14)
		if e != nil || i > 9999 || strconv.FormatUint(i, 10) != p {
			return 0
		}
		n = n*10000 + int64(i)
	}
	return n
}
func (e Envelope) Verify(current string) (Metadata, error) {
	der, _ := base64.StdEncoding.DecodeString(strings.TrimSpace(publisher))
	cert, err := x509.ParseCertificate(der)
	now := time.Now()
	if err != nil || now.Before(cert.NotBefore) || now.After(cert.NotAfter) {
		return Metadata{}, invalid
	}
	return e.verify(cert.PublicKey.(*rsa.PublicKey), current, now.Unix())
}
func (e Envelope) verify(key *rsa.PublicKey, current string, now int64) (Metadata, error) {
	hash := sha256.Sum256(e.Body)
	var m Metadata
	if rsa.VerifyPKCS1v15(key, crypto.SHA256, hash[:], e.Signature) != nil || json.Unmarshal(e.Body, &m) != nil ||
		m.Product != "TtsDeviceAgent" || m.Platform != "windows-amd64" || m.Channel != "stable" || m.Protocol != 1 ||
		m.Sequence != Sequence(m.Version) || Sequence(current) == 0 || m.Sequence <= Sequence(current) ||
		m.Issued > now || m.Expires <= now || m.Size <= 0 || m.Size > 64<<20 || !regexp.MustCompile("^[0-9a-f]{64}$").MatchString(m.SHA256) {
		return Metadata{}, invalid
	}
	return m, nil
}
func (m Metadata) Valid(data []byte) bool {
	return int64(len(data)) == m.Size && fmt.Sprintf("%x", sha256.Sum256(data)) == m.SHA256
}

// Only unpack the exact in-memory bytes that were authenticated.
func (m Metadata) Extract(data []byte, dir string) error {
	if !m.Valid(data) {
		return invalid
	}
	z, err := zip.NewReader(bytes.NewReader(data), m.Size)
	if err != nil || len(z.File) > 128 {
		return invalid
	}
	safe := regexp.MustCompile("^[a-zA-Z0-9_+.-]+(/[a-zA-Z0-9_+.-]+)?$")
	files := map[string][]byte{}
	budget := int64(160 << 20)
	for _, f := range z.File {
		n := f.Name
		if !safe.MatchString(n) || !filepath.IsLocal(n) || strings.Contains(n, "..") || strings.HasSuffix(n, ".") || strings.Contains(n, "./") || !f.Mode().IsRegular() || strings.EqualFold(n, "DEVELOPMENT") {
			return invalid
		}
		for k := range files {
			if strings.EqualFold(n, k) {
				return invalid
			}
		}
		r, err := f.Open()
		if err != nil {
			return invalid
		}
		b, err := io.ReadAll(io.LimitReader(r, budget+1))
		r.Close()
		budget -= int64(len(b))
		if err != nil || budget < 0 {
			return invalid
		}
		files[n] = b
	}
	if strings.TrimSpace(string(files["VERSION"])) != m.Version || len(files["SHA256SUMS.p7s"]) == 0 {
		return invalid
	}
	for _, n := range []string{"agent.exe", "agentctl.exe", "tray.exe", "updater.exe", "setup.ps1", "install-device-agent.ps1", "platform-tools/adb.exe", "platform-tools/AdbWinApi.dll", "platform-tools/AdbWinUsbApi.dll", "assets/scrcpy-server-v3.3.3"} {
		if len(files[n]) == 0 {
			return invalid
		}
	}
	sums := map[string]bool{}
	for _, line := range strings.Split(strings.TrimSpace(string(files["SHA256SUMS"])), "\n") {
		h, n, ok := strings.Cut(line, "  ")
		if !ok || sums[n] || files[n] == nil || fmt.Sprintf("%x", sha256.Sum256(files[n])) != h {
			return invalid
		}
		sums[n] = true
	}
	if len(sums) != len(files)-2 || sums["SHA256SUMS"] || sums["SHA256SUMS.p7s"] {
		return invalid
	}
	if err = os.Mkdir(dir, 0755); err != nil {
		return err
	}
	// Only clean up the directory exclusively created above.
	defer func() {
		if err != nil {
			os.RemoveAll(dir)
		}
	}()
	for n, b := range files {
		p := filepath.Join(dir, n)
		if err = os.MkdirAll(filepath.Dir(p), 0755); err != nil {
			return err
		}
		if err = os.WriteFile(p, b, 0644); err != nil {
			return err
		}
	}
	return nil
}
