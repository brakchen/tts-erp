package erp

import (
	"bytes"
	"context"
	"crypto/x509"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"path"
	"regexp"
	"strconv"
	"strings"
	"time"
)

type Result struct {
	ServerDate time.Time
	Status     int
	ETag       string
	RetryAfter time.Duration
	Code       string
}

func ValidBase(base string) bool {
	u, e := url.Parse(base)
	if e != nil || u.Scheme != "https" || u.Hostname() == "" || u.User != nil || strings.ContainsAny(base, "?#%\\") {
		return false
	}
	p := strings.TrimSuffix(u.Path, "/")
	return p == "" || path.Clean(p) == p
}

var safeCode = regexp.MustCompile("^[A-Z][A-Z0-9_]{0,63}$")

func Do(ctx context.Context, h *http.Client, base, endpoint, token, etag string, body, out any) (Result, error) {
	var result Result
	if !ValidBase(base) {
		return result, errors.New("INVALID_BASE")
	}
	method := "GET"
	var reader io.Reader
	if body != nil {
		method = "POST"
		b, err := json.Marshal(body)
		if err != nil {
			return result, errors.New("INVALID_REQUEST")
		}
		reader = bytes.NewReader(b)
	}
	ctx, cancel := context.WithTimeout(ctx, 5*time.Second)
	defer cancel()
	req, err := http.NewRequestWithContext(ctx, method, strings.TrimSuffix(base, "/")+"/v2/device-agents"+endpoint, reader)
	if err != nil {
		return result, errors.New("INVALID_REQUEST")
	}
	if body != nil {
		req.Header.Set("Content-Type", "application/json")
	}
	if token != "" {
		req.Header.Set("Authorization", "Bearer "+token)
	}
	if etag != "" {
		req.Header.Set("If-None-Match", etag)
	}
	client := *h
	client.Jar = nil
	client.CheckRedirect = func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }
	resp, err := client.Do(req)
	if err != nil {
		if ctx.Err() != nil {
			return result, ctx.Err()
		}
		var cert x509.CertificateInvalidError
		if errors.As(err, &cert) {
			return result, errors.New("TLS_CERT_OR_CLOCK")
		}
		return result, errors.New("ERP_NETWORK")
	}
	defer resp.Body.Close()
	result.ServerDate, _ = http.ParseTime(resp.Header.Get("Date"))
	result.Status = resp.StatusCode
	result.ETag = resp.Header.Get("ETag")
	if result.Status == 304 && etag != "" && result.ETag == etag {
		return result, nil
	}
	data, err := io.ReadAll(io.LimitReader(resp.Body, 262145))
	if err != nil || len(data) > 262144 {
		return result, errors.New("INVALID_RESPONSE")
	}
	if result.Status != 200 && result.Status != 201 {
		var failure struct{ Detail struct{ Code string } }
		if json.Unmarshal(data, &failure) == nil && safeCode.MatchString(failure.Detail.Code) {
			result.Code = failure.Detail.Code
		}
		if result.Status == 429 {
			v := resp.Header.Get("Retry-After")
			if n, e := strconv.ParseUint(v, 10, 32); e == nil {
				result.RetryAfter = time.Duration(n) * time.Second
			} else if t, e := http.ParseTime(v); e == nil {
				result.RetryAfter = time.Until(t)
			}
		}
		return result, fmt.Errorf("ERP_HTTP_%d", result.Status)
	}
	if out != nil && (bytes.Equal(bytes.TrimSpace(data), []byte("null")) || json.Unmarshal(data, out) != nil) {
		return result, errors.New("INVALID_RESPONSE")
	}
	return result, nil
}
