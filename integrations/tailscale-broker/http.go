package main

import (
	"bufio"
	"bytes"
	"context"
	"crypto/tls"
	"encoding/base64"
	"errors"
	"io"
	"net"
	"net/http"
	"net/netip"
	"net/url"
	"strings"
	"time"
	"unicode/utf8"
)

// HTTP mode (#485 slice 4): one pinned target, fixed by the start frame for the
// life of the process. A request frame names only a method, a path under the
// target's prefix, headers and a bounded body - never a host, port, scheme or
// absolute URL - and the dial destination comes only from the live netmap's
// address for the pinned peer, rechecked before every request. Redirects are
// returned, never followed: following one could leave the pinned peer.

const (
	maxHTTPBodyBytes     = 256 << 10
	maxHTTPResponseBytes = 1 << 20
	maxHTTPPathBytes     = 4096
	maxHTTPHeaders       = 32
	maxHTTPHeaderValue   = 4096
	httpChunkBytes       = 256 << 10
)

// httpTarget is fixed by the start frame; nothing later can widen it.
type httpTarget struct {
	PeerID     string `json:"peer_id"`
	Scheme     string `json:"scheme"`
	Port       int    `json:"port"`
	PathPrefix string `json:"path_prefix"`
}

func (target httpTarget) valid() bool {
	if target.PeerID == "" || len(target.PeerID) > 128 {
		return false
	}
	if target.Scheme != "http" && target.Scheme != "https" {
		return false
	}
	if target.Port < 1 || target.Port > 65535 {
		return false
	}
	return validPathPrefix(target.PathPrefix)
}

// validPathPrefix: "" (the whole service) or an absolute path with no query,
// fragment, backslash, control character or dot segment.
func validPathPrefix(prefix string) bool {
	if prefix == "" || prefix == "/" {
		return true
	}
	if len(prefix) > 512 || !strings.HasPrefix(prefix, "/") {
		return false
	}
	if strings.ContainsAny(prefix, "?#\\") || !utf8.ValidString(prefix) {
		return false
	}
	for _, segment := range strings.Split(strings.TrimSuffix(prefix, "/"), "/")[1:] {
		if segment == "" || segment == "." || segment == ".." {
			return false
		}
		for _, r := range segment {
			if r < 0x20 || r == 0x7f || r == ' ' {
				return false
			}
		}
	}
	return true
}

// prefix is the confinement root: "/" when the target names none.
func (target httpTarget) prefix() string {
	if target.PathPrefix == "" {
		return "/"
	}
	if len(target.PathPrefix) > 1 {
		return strings.TrimSuffix(target.PathPrefix, "/")
	}
	return target.PathPrefix
}

// confinedPath validates one request path against the pinned prefix and
// returns it with its query, or false. An absolute URL, a protocol-relative
// path, a backslash, a dot segment (raw or percent-encoded) and anything
// outside the prefix are all refused - the path is the only part of the
// destination a caller may choose, and only inside the prefix.
func (target httpTarget) confinedPath(raw string) (string, bool) {
	if raw == "" || len(raw) > maxHTTPPathBytes || !strings.HasPrefix(raw, "/") ||
		strings.HasPrefix(raw, "//") || strings.Contains(raw, "://") ||
		strings.ContainsAny(raw, "\\#") || !utf8.ValidString(raw) {
		return "", false
	}
	for i := 0; i < len(raw); i++ {
		if raw[i] < 0x21 || raw[i] == 0x7f {
			return "", false
		}
	}
	path, query, _ := strings.Cut(raw, "?")
	decoded, err := url.PathUnescape(path)
	if err != nil || strings.Contains(decoded, "\\") {
		return "", false
	}
	for _, segment := range strings.Split(decoded, "/")[1:] {
		if segment == "." || segment == ".." {
			return "", false
		}
	}
	prefix := target.prefix()
	if prefix != "/" && path != prefix && !strings.HasPrefix(path, prefix+"/") {
		return "", false
	}
	if query != "" {
		return path + "?" + query, true
	}
	return path, true
}

// hopByHop headers are the connection's, not the caller's; Host and
// Content-Length name the destination and framing this broker owns.
var refusedRequestHeaders = map[string]bool{
	"host": true, "content-length": true, "connection": true,
	"keep-alive": true, "proxy-connection": true, "proxy-authorization": true,
	"proxy-authenticate": true, "te": true, "trailer": true,
	"transfer-encoding": true, "upgrade": true, "expect": true,
}

func validHeaderName(name string) bool {
	if name == "" || len(name) > 128 {
		return false
	}
	for _, r := range name {
		if r <= ' ' || r >= 0x7f || strings.ContainsRune(`()<>@,;:\"/[]?={}`, r) {
			return false
		}
	}
	return true
}

// validRequestHeaders: caller headers pass through - Authorization included,
// since the target's own service may need it - except the refused set above.
func validRequestHeaders(headers map[string]string) bool {
	if len(headers) > maxHTTPHeaders {
		return false
	}
	for name, value := range headers {
		if !validHeaderName(name) || refusedRequestHeaders[strings.ToLower(name)] {
			return false
		}
		if len(value) > maxHTTPHeaderValue || strings.ContainsAny(value, "\r\n") {
			return false
		}
		for i := 0; i < len(value); i++ {
			if (value[i] < 0x20 && value[i] != '\t') || value[i] == 0x7f {
				return false
			}
		}
	}
	return true
}

type httpRequest struct {
	id       uint64
	method   string
	path     string
	headers  map[string]string
	body     []byte
	maxBytes int64
}

// httpRequestFrom accepts one http_request frame against the pinned target.
func httpRequestFrom(frame controlFrame, target httpTarget) (httpRequest, bool) {
	if frame.Sequence != nil || frame.OK != nil || frame.Error != "" ||
		frame.ID == nil || *frame.ID == 0 || frame.Path == nil ||
		frame.Method == nil || frame.MaxBytes == nil ||
		*frame.MaxBytes < 1 || *frame.MaxBytes > maxHTTPResponseBytes {
		return httpRequest{}, false
	}
	if *frame.Method != http.MethodGet && *frame.Method != http.MethodPost {
		return httpRequest{}, false
	}
	path, ok := target.confinedPath(*frame.Path)
	if !ok || !validRequestHeaders(frame.Headers) {
		return httpRequest{}, false
	}
	request := httpRequest{
		id: *frame.ID, method: *frame.Method, path: path,
		headers: frame.Headers, maxBytes: *frame.MaxBytes,
	}
	if frame.BodyB64 != nil && *frame.BodyB64 != "" {
		body, err := base64.StdEncoding.DecodeString(*frame.BodyB64)
		if err != nil || len(body) > maxHTTPBodyBytes {
			return httpRequest{}, false
		}
		request.body = body
	}
	if request.method == http.MethodGet && len(request.body) > 0 {
		return httpRequest{}, false
	}
	return request, true
}

type httpReadyEvent struct {
	Type string `json:"type"`
}

type httpResponseEvent struct {
	Type    string              `json:"type"`
	ID      uint64              `json:"id"`
	Status  int                 `json:"status"`
	Headers map[string][]string `json:"headers"`
}

// httpDialer dials the pinned peer; production goes through the tsnet node,
// tests through a local listener. The address is already netmap-chosen.
type httpDialer func(ctx context.Context, node tailnetNode, address netip.Addr, target httpTarget, dnsName string) (net.Conn, error)

func dialHTTPTarget(ctx context.Context, node tailnetNode, address netip.Addr, target httpTarget, dnsName string) (net.Conn, error) {
	conn, err := node.Dial(ctx, "tcp", netip.AddrPortFrom(address, uint16(target.Port)).String())
	if err != nil {
		return nil, errHTTPUnreachable
	}
	if target.Scheme != "https" {
		return conn, nil
	}
	// TLS is verified against the system roots with the peer's own DNS name
	// from the live netmap as ServerName; there is no insecure fallback, and
	// a peer with no DNS name cannot be verified, so it is refused.
	serverName := strings.TrimSuffix(dnsName, ".")
	if serverName == "" {
		_ = conn.Close()
		return nil, errHTTPTLS
	}
	tlsConn := tls.Client(conn, &tls.Config{
		ServerName: serverName,
		MinVersion: tls.VersionTLS12,
	})
	if err := tlsConn.HandshakeContext(ctx); err != nil {
		_ = conn.Close()
		return nil, errHTTPTLS
	}
	return tlsConn, nil
}

var (
	errHTTPUnreachable = errors.New("unreachable")
	errHTTPTLS         = errors.New("tls_failed")
	errHTTPTimeout     = errors.New("timeout")
	errHTTPFailed      = errors.New("io_failed")
)

// responseHeaders caps what crosses back and drops hop-by-hop headers and
// Set-Cookie: a session cookie the service set is not the caller's to replay
// through an agent or workflow output.
func responseHeaders(header http.Header) map[string][]string {
	out := make(map[string][]string)
	for name, values := range header {
		lower := strings.ToLower(name)
		if refusedRequestHeaders[lower] || lower == "set-cookie" || len(out) >= 64 {
			continue
		}
		kept := make([]string, 0, min(len(values), 8))
		for _, value := range values[:min(len(values), 8)] {
			if len(value) > maxHTTPHeaderValue {
				value = value[:maxHTTPHeaderValue]
			}
			kept = append(kept, value)
		}
		out[http.CanonicalHeaderKey(name)] = kept
	}
	return out
}

type httpSession struct {
	node    tailnetNode
	target  httpTarget
	address netip.Addr
	dnsName string
	writer  *eventWriter
	config  brokerConfig
	dial    httpDialer
}

// stillPinned re-reads the live netmap: the peer must still be there, unexpired,
// at the same address with the same DNS name this process pinned.
func (s *httpSession) stillPinned() bool {
	status, err := getStatus(s.node, s.config)
	if err != nil {
		return false
	}
	address, dnsName, ok := peerEndpoint(status, s.target.PeerID)
	return ok && address == s.address && dnsName == s.dnsName
}

func (s *httpSession) fail(request httpRequest, err error) error {
	code := errHTTPFailed.Error()
	switch {
	case errors.Is(err, errHTTPUnreachable):
		code = errHTTPUnreachable.Error()
	case errors.Is(err, errHTTPTLS):
		code = errHTTPTLS.Error()
	case errors.Is(err, errHTTPTimeout), errors.Is(err, context.DeadlineExceeded):
		code = errHTTPTimeout.Error()
	}
	return s.writer.emit(smbFailedEvent{Type: "failed", ID: request.id, Code: code})
}

// roundTrip sends one request on a fresh connection to the pinned peer and
// streams the bounded answer back as response/data/done frames.
func (s *httpSession) roundTrip(ctx context.Context, request httpRequest) error {
	conn, err := s.dial(ctx, s.node, s.address, s.target, s.dnsName)
	if err != nil {
		return s.fail(request, err)
	}
	defer conn.Close()
	if deadline, ok := ctx.Deadline(); ok {
		_ = conn.SetDeadline(deadline)
	}
	parsed, err := url.ParseRequestURI(request.path)
	if err != nil {
		return s.fail(request, errHTTPFailed)
	}
	host := strings.TrimSuffix(s.dnsName, ".")
	if host == "" {
		host = netip.AddrPortFrom(s.address, uint16(s.target.Port)).String()
	}
	wire := &http.Request{
		Method:        request.method,
		URL:           parsed,
		Proto:         "HTTP/1.1",
		ProtoMajor:    1,
		ProtoMinor:    1,
		Host:          host,
		Header:        make(http.Header),
		ContentLength: int64(len(request.body)),
		Close:         true,
	}
	for name, value := range request.headers {
		wire.Header.Set(name, value)
	}
	if len(request.body) > 0 {
		wire.Body = io.NopCloser(bytes.NewReader(request.body))
	}
	if err := wire.Write(conn); err != nil {
		return s.fail(request, errHTTPFailed)
	}
	response, err := http.ReadResponse(bufio.NewReader(conn), wire)
	if err != nil {
		if ctx.Err() != nil {
			return s.fail(request, errHTTPTimeout)
		}
		return s.fail(request, errHTTPFailed)
	}
	defer response.Body.Close()
	if err := s.writer.emit(httpResponseEvent{
		Type: "http_response", ID: request.id,
		Status: response.StatusCode, Headers: responseHeaders(response.Header),
	}); err != nil {
		return err
	}
	buffer := make([]byte, httpChunkBytes)
	var total int64
	truncated := false
	for {
		n, readErr := response.Body.Read(buffer)
		if n > 0 {
			chunk := buffer[:n]
			if total+int64(n) > request.maxBytes {
				chunk = chunk[:request.maxBytes-total]
				truncated = true
			}
			if len(chunk) > 0 {
				encoded := base64.StdEncoding.EncodeToString(chunk)
				if err := s.writer.emit(smbDataEvent{Type: "data", ID: request.id, Data: encoded}); err != nil {
					return err
				}
				total += int64(len(chunk))
			}
			if truncated {
				break
			}
		}
		if errors.Is(readErr, io.EOF) {
			break
		}
		if readErr != nil {
			if ctx.Err() != nil {
				return s.fail(request, errHTTPTimeout)
			}
			return s.fail(request, errHTTPFailed)
		}
	}
	return s.writer.emit(smbDoneEvent{Type: "done", ID: request.id, Truncated: truncated})
}

// serveHTTP waits for the pinned peer in the live netmap, then answers one
// request at a time. It returns the completion reason or a fixed error code.
func serveHTTP(
	target httpTarget,
	node tailnetNode,
	control *controlSession,
	writer *eventWriter,
	config brokerConfig,
) (string, string) {
	var address netip.Addr
	var dnsName string
	deadline := time.NewTimer(config.statusDuration)
	defer deadline.Stop()
	for {
		status, err := getStatus(node, config)
		if err != nil {
			return "", "status_unavailable"
		}
		if err := writer.emit(statusToEvent(status, false)); err != nil {
			return "", "status_unavailable"
		}
		if found, dns, ok := peerEndpoint(status, target.PeerID); ok {
			address, dnsName = found, dns
			break
		}
		select {
		case <-control.fatal:
			return "", control.failureCode()
		case <-control.stop:
			return "stopped", ""
		case <-deadline.C:
			return "", "peer_unavailable"
		case <-time.After(config.statusInterval):
		}
	}

	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	go func() {
		select {
		case <-control.fatal:
		case <-control.stop:
		case <-ctx.Done():
		}
		cancel()
	}()

	dial := config.httpDial
	if dial == nil {
		dial = dialHTTPTarget
	}
	session := &httpSession{
		node: node, target: target, address: address, dnsName: dnsName,
		writer: writer, config: config, dial: dial,
	}
	if err := writer.emit(httpReadyEvent{Type: "http_ready"}); err != nil {
		return "", "status_unavailable"
	}
	for {
		select {
		case <-control.fatal:
			return "", control.failureCode()
		case <-control.stop:
			return "stopped", ""
		case request := <-control.httpRequests:
			if !session.stillPinned() {
				return "", "peer_unavailable"
			}
			opCtx, opCancel := context.WithTimeout(ctx, config.httpRequestTimeout)
			err := session.roundTrip(opCtx, request)
			opCancel()
			if err != nil {
				return "", "status_unavailable"
			}
		}
	}
}

