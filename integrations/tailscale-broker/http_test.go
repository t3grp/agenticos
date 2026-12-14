package main

import (
	"bytes"
	"context"
	"encoding/base64"
	"encoding/json"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"net/netip"
	"strings"
	"testing"
	"time"

	"tailscale.com/ipn/ipnstate"
)

func testHTTPTarget() httpTarget {
	return httpTarget{PeerID: "nas", Scheme: "http", Port: 8080, PathPrefix: "/api"}
}

func TestHTTPTargetValid(t *testing.T) {
	for _, target := range []httpTarget{
		testHTTPTarget(),
		{PeerID: "nas", Scheme: "https", Port: 443},
		{PeerID: "nas", Scheme: "http", Port: 80, PathPrefix: "/"},
	} {
		if !target.valid() {
			t.Fatalf("refused valid target %+v", target)
		}
	}
	for _, target := range []httpTarget{
		{Scheme: "http", Port: 80},
		{PeerID: "nas", Scheme: "ftp", Port: 80},
		{PeerID: "nas", Scheme: "http", Port: 0},
		{PeerID: "nas", Scheme: "http", Port: 65536},
		{PeerID: "nas", Scheme: "http", Port: 80, PathPrefix: "api"},
		{PeerID: "nas", Scheme: "http", Port: 80, PathPrefix: "/a/../b"},
		{PeerID: "nas", Scheme: "http", Port: 80, PathPrefix: "/a?x=1"},
		{PeerID: "nas", Scheme: "http", Port: 80, PathPrefix: `/a\b`},
	} {
		if target.valid() {
			t.Fatalf("accepted invalid target %+v", target)
		}
	}
}

func TestHTTPConfinedPath(t *testing.T) {
	target := testHTTPTarget()
	for raw, want := range map[string]string{
		"/api":            "/api",
		"/api/items?a=1":  "/api/items?a=1",
		"/api/":           "/api/",
	} {
		if got, ok := target.confinedPath(raw); !ok || got != want {
			t.Fatalf("confinedPath(%q) = %q, %v; want %q", raw, got, ok, want)
		}
	}
	for _, raw := range []string{
		"", "api/items", "/other", "/apix", "//evil.example/api",
		"http://evil.example/api", "/api/../secret", "/api/%2e%2e/secret",
		`/api\items`, "/api/items#frag", "/api/items with space",
	} {
		if _, ok := target.confinedPath(raw); ok {
			t.Fatalf("confinedPath(%q) accepted", raw)
		}
	}
	// No prefix confines to the whole service, but never off the peer.
	open := httpTarget{PeerID: "nas", Scheme: "http", Port: 80}
	if _, ok := open.confinedPath("/anything/at/all"); !ok {
		t.Fatal("open target refused a plain path")
	}
	if _, ok := open.confinedPath("//evil.example/"); ok {
		t.Fatal("open target accepted a protocol-relative path")
	}
}

func httpFrame(method, path string) controlFrame {
	id := uint64(1)
	maxBytes := int64(1024)
	return controlFrame{
		Type: "http_request", ID: &id, Method: &method, Path: &path, MaxBytes: &maxBytes,
	}
}

func TestHTTPRequestFrom(t *testing.T) {
	target := testHTTPTarget()
	frame := httpFrame("POST", "/api/items")
	frame.Headers = map[string]string{"Authorization": "Bearer x", "Content-Type": "application/json"}
	body := base64.StdEncoding.EncodeToString([]byte(`{"a":1}`))
	frame.BodyB64 = &body
	request, ok := httpRequestFrom(frame, target)
	if !ok || string(request.body) != `{"a":1}` || request.method != "POST" {
		t.Fatalf("valid request refused: %+v %v", request, ok)
	}

	refused := []controlFrame{
		httpFrame("DELETE", "/api/items"),
		httpFrame("GET", "/outside"),
		httpFrame("GET", "https://evil.example/api"),
	}
	host := httpFrame("GET", "/api")
	host.Headers = map[string]string{"Host": "evil.example"}
	refused = append(refused, host)
	hop := httpFrame("GET", "/api")
	hop.Headers = map[string]string{"Connection": "keep-alive"}
	refused = append(refused, hop)
	length := httpFrame("POST", "/api")
	length.Headers = map[string]string{"Content-Length": "3"}
	refused = append(refused, length)
	big := httpFrame("POST", "/api")
	encoded := base64.StdEncoding.EncodeToString(make([]byte, maxHTTPBodyBytes+1))
	big.BodyB64 = &encoded
	refused = append(refused, big)
	getBody := httpFrame("GET", "/api")
	getBody.BodyB64 = &body
	refused = append(refused, getBody)
	overCap := httpFrame("GET", "/api")
	*overCap.MaxBytes = maxHTTPResponseBytes + 1
	refused = append(refused, overCap)
	for index, frame := range refused {
		if _, ok := httpRequestFrom(frame, target); ok {
			t.Fatalf("refused case %d accepted", index)
		}
	}
}

func TestHTTPStillPinned(t *testing.T) {
	status := peerStatus("100.64.0.2")
	for _, peer := range status.Peer {
		peer.DNSName = "nas.example.ts.net."
	}
	session := &httpSession{
		node:    &fakeNode{statuses: []*ipnstate.Status{status}},
		target:  testHTTPTarget(),
		address: netip.MustParseAddr("100.64.0.2"),
		dnsName: "nas.example.ts.net.",
		config:  fastBrokerConfig(),
	}
	if !session.stillPinned() {
		t.Fatal("pinned peer not recognised")
	}
	session.address = netip.MustParseAddr("100.64.0.3")
	if session.stillPinned() {
		t.Fatal("moved peer still pinned")
	}
}

func TestHTTPRoundTripStreamsBoundedAnswer(t *testing.T) {
	var seenPath, seenAuth string
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		seenPath = r.URL.RequestURI()
		seenAuth = r.Header.Get("Authorization")
		w.Header().Set("Set-Cookie", "session=secret")
		w.Header().Set("X-Answer", "yes")
		w.WriteHeader(http.StatusCreated)
		_, _ = io.WriteString(w, strings.Repeat("x", 100))
	}))
	defer server.Close()
	address := server.Listener.Addr().String()

	var out bytes.Buffer
	session := &httpSession{
		target:  testHTTPTarget(),
		address: netip.MustParseAddr("100.64.0.2"),
		dnsName: "nas.example.ts.net.",
		writer:  newEventWriter(&out),
		config:  fastBrokerConfig(),
		dial: func(ctx context.Context, _ tailnetNode, _ netip.Addr, _ httpTarget, _ string) (net.Conn, error) {
			var dialer net.Dialer
			return dialer.DialContext(ctx, "tcp", address)
		},
	}
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	request := httpRequest{
		id: 7, method: "POST", path: "/api/items?a=1",
		headers: map[string]string{"Authorization": "Bearer x"}, maxBytes: 10,
	}
	if err := session.roundTrip(ctx, request); err != nil {
		t.Fatal(err)
	}
	if seenPath != "/api/items?a=1" || seenAuth != "Bearer x" {
		t.Fatalf("server saw %q auth %q", seenPath, seenAuth)
	}
	lines := strings.Split(strings.TrimSpace(out.String()), "\n")
	if len(lines) != 3 {
		t.Fatalf("frames: %s", out.String())
	}
	var response httpResponseEvent
	if err := json.Unmarshal([]byte(lines[0]), &response); err != nil {
		t.Fatal(err)
	}
	if response.Status != http.StatusCreated || response.Headers["X-Answer"][0] != "yes" {
		t.Fatalf("response frame %+v", response)
	}
	if _, leaked := response.Headers["Set-Cookie"]; leaked {
		t.Fatal("Set-Cookie crossed back")
	}
	var done smbDoneEvent
	if err := json.Unmarshal([]byte(lines[2]), &done); err != nil || !done.Truncated {
		t.Fatalf("done frame %s err %v", lines[2], err)
	}
}

func TestHTTPDialRefusesHTTPSWithoutDNSName(t *testing.T) {
	node := &fakeNode{dial: func(string) (net.Conn, error) {
		client, server := net.Pipe()
		_ = server.Close()
		return client, nil
	}}
	target := httpTarget{PeerID: "nas", Scheme: "https", Port: 443}
	_, err := dialHTTPTarget(
		context.Background(), node, netip.MustParseAddr("100.64.0.2"), target, "",
	)
	if err != errHTTPTLS {
		t.Fatalf("err = %v, want tls_failed", err)
	}
}
