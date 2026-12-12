package main

import (
	"bufio"
	"context"
	"encoding/base64"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"net/netip"
	"reflect"
	"slices"
	"strings"
	"testing"
	"time"

	"tailscale.com/ipn/ipnstate"
	"tailscale.com/tailcfg"
	"tailscale.com/types/key"
)

func peerStatus(addresses ...string) *ipnstate.Status {
	status := readyStatus()
	peer := &ipnstate.PeerStatus{ID: tailcfg.StableNodeID("nas"), HostName: "nas"}
	for _, address := range addresses {
		peer.TailscaleIPs = append(peer.TailscaleIPs, netip.MustParseAddr(address))
	}
	status.Peer = map[key.NodePublic]*ipnstate.PeerStatus{key.NewNode().Public(): peer}
	return status
}

type fakeShare struct {
	entries map[string]smbEntry
	files   map[string]string
	listing map[string][]smbEntry
	opened  []string
	closed  bool
}

func (f *fakeShare) Lstat(_ context.Context, path string) (smbEntry, error) {
	entry, ok := f.entries[path]
	if !ok {
		return smbEntry{}, errNotFound
	}
	return entry, nil
}

func (f *fakeShare) ReadDir(_ context.Context, path string, limit int) ([]smbEntry, error) {
	entries, ok := f.listing[path]
	if !ok {
		return nil, errors.New("server text that must not travel")
	}
	return entries[:min(limit, len(entries))], nil
}

func (f *fakeShare) ReadDirChecked(ctx context.Context, path string, limit int, _ smbEntry) ([]smbEntry, error) {
	return f.ReadDir(ctx, path, limit)
}

func (f *fakeShare) Open(_ context.Context, path string) (io.ReadCloser, error) {
	f.opened = append(f.opened, path)
	return io.NopCloser(strings.NewReader(f.files[path])), nil
}

func (f *fakeShare) OpenChecked(ctx context.Context, path string, _ smbEntry) (io.ReadCloser, error) {
	return f.Open(ctx, path)
}

func (f *fakeShare) ReleaseDirectories() {}

func (f *fakeShare) Close() error {
	f.closed = true
	return nil
}

func newFakeShare() *fakeShare {
	return &fakeShare{
		entries: map[string]smbEntry{
			"":                     {Dir: true},
			"docs":                 {Name: "docs", Dir: true},
			`docs\Zażółć 文件.txt`:   {Name: "Zażółć 文件.txt", Size: 5},
			`docs\link`:            {Name: "link", Dir: true, Reparse: true},
			`docs\link\secret.txt`: {Name: "secret.txt", Size: 6},
			`docs\shortcut.txt`:    {Name: "shortcut.txt", Reparse: true},
			`docs\grew.bin`:        {Name: "grew.bin", Size: 1},
			`docs\huge.bin`:        {Name: "huge.bin", Size: 1 << 40},
		},
		files: map[string]string{`docs\Zażółć 文件.txt`: "hello", `docs\grew.bin`: "far longer than listed"},
		listing: map[string][]smbEntry{"docs": {
			{Name: "."},
			{Name: "Zażółć 文件.txt", Size: 5, Modified: 7},
			{Name: "link", Dir: true, Reparse: true},
			{Name: "bad:stream"},
		}},
	}
}

type smbRun struct {
	t      *testing.T
	input  *io.PipeWriter
	events *bufio.Scanner
	done   chan error
	dialed []string
}

func startSMB(t *testing.T, share *fakeShare, status *ipnstate.Status) *smbRun {
	t.Helper()
	input, parent := io.Pipe()
	output, child := io.Pipe()
	node := &fakeNode{statuses: []*ipnstate.Status{status}}
	run := &smbRun{t: t, input: parent, events: bufio.NewScanner(output), done: make(chan error, 1)}
	run.events.Buffer(make([]byte, 64<<10), maxFrameBytes)
	config := fastBrokerConfig()
	config.heartbeatTimeout = 5 * time.Second
	config.smbConnectTimeout = time.Second
	config.smbRequestTimeout = time.Second
	config.mount = func(context.Context, net.Conn, smbTarget) (shareReader, error) { return share, nil }
	node.dial = func(address string) (net.Conn, error) {
		run.dialed = append(run.dialed, address)
		near, far := net.Pipe()
		t.Cleanup(func() { _ = far.Close() })
		return near, nil
	}
	start, err := json.Marshal(startFrame{
		Version: protocolVersion, Type: "start", ConnectionID: "123e4567-e89b-12d3-a456-426614174000",
		Hostname: "broker-1", Mode: modeSMB, State: map[string]string{"_machinekey": "a2V5"},
		SMB: &smbTarget{PeerID: "nas", Share: "team", Username: "reader", Password: "pw-value"},
	})
	if err != nil {
		t.Fatal(err)
	}
	factory := func(string, string, *snapshotStore) (tailnetNode, error) { return node, nil }
	go func() {
		err := runBroker(input, child, t.TempDir(), factory, config)
		_ = child.Close()
		run.done <- err
	}()
	run.send(string(start))
	t.Cleanup(func() { _ = parent.Close(); _ = output.Close() })
	return run
}

func (r *smbRun) send(frame string) {
	go func() { _, _ = io.WriteString(r.input, frame+"\n") }()
}

// next returns the next event that is not a status update.
func (r *smbRun) next() map[string]any {
	r.t.Helper()
	for r.events.Scan() {
		if strings.Contains(r.events.Text(), "pw-value") {
			r.t.Fatal("an event carried the password")
		}
		var event map[string]any
		if err := json.Unmarshal(r.events.Bytes(), &event); err != nil {
			r.t.Fatal(err)
		}
		if event["type"] != "status" {
			return event
		}
	}
	r.t.Fatal("broker output ended")
	return nil
}

func (r *smbRun) ready() {
	r.t.Helper()
	if event := r.next(); event["type"] != "smb_ready" {
		r.t.Fatalf("expected smb_ready, got %v", event)
	}
}

func TestSMBDialsOnlyTheSelectedPeerOnPort445(t *testing.T) {
	run := startSMB(t, newFakeShare(), peerStatus("fd7a:115c:a1e0::2", "100.64.0.2"))
	run.ready()
	if !slices.Equal(run.dialed, []string{"100.64.0.2:445"}) {
		t.Fatalf("dialed %v", run.dialed)
	}
}

func TestSMBListsAndReadsFromTheShareRoot(t *testing.T) {
	share := newFakeShare()
	run := startSMB(t, share, peerStatus("100.64.0.2"))
	run.ready()

	run.send(`{"type":"list","id":1,"path":"docs"}`)
	entries := run.next()
	if names := entries["entries"].([]any); len(names) != 2 {
		t.Fatalf("entries %v", names)
	}
	// The unusable name was dropped, so the listing says it is partial.
	if done := run.next(); done["type"] != "done" || done["truncated"] != true {
		t.Fatalf("done %v", done)
	}

	run.send(`{"type":"read","id":2,"path":"docs/Zażółć 文件.txt","max_bytes":100}`)
	data := run.next()
	decoded, err := base64.StdEncoding.DecodeString(data["data"].(string))
	if err != nil || string(decoded) != "hello" {
		t.Fatalf("data %v %v", data, err)
	}
	if done := run.next(); done["type"] != "done" {
		t.Fatalf("done %v", done)
	}
	run.send(`{"type":"stop"}`)
	if done := run.next(); done["type"] != "complete" {
		t.Fatalf("complete %v", done)
	}
	if err := <-run.done; err != nil || !share.closed {
		t.Fatalf("err=%v closed=%v", err, share.closed)
	}
}

func TestSMBRefusesTraversalReparsePointsAndOversizedFiles(t *testing.T) {
	share := newFakeShare()
	run := startSMB(t, share, peerStatus("100.64.0.2"))
	run.ready()
	cases := []struct{ frame, code string }{
		{`{"type":"list","id":1,"path":".."}`, "refused"},
		{`{"type":"list","id":2,"path":"a/../.."}`, "refused"},
		{`{"type":"list","id":3,"path":"/abs"}`, "refused"},
		{`{"type":"list","id":4,"path":"a\\b"}`, "refused"},
		{`{"type":"read","id":5,"path":"x:stream","max_bytes":9}`, "refused"},
		{`{"type":"list","id":6,"path":"docs/link"}`, "refused"},
		{`{"type":"read","id":7,"path":"docs/link/secret.txt","max_bytes":99}`, "refused"},
		{`{"type":"read","id":8,"path":"docs/shortcut.txt","max_bytes":99}`, "refused"},
		{`{"type":"read","id":9,"path":"docs/huge.bin","max_bytes":99}`, "too_large"},
		{`{"type":"read","id":10,"path":"docs/missing","max_bytes":99}`, "not_found"},
		{`{"type":"list","id":11,"path":"docs/Zażółć 文件.txt"}`, "refused"},
	}
	for _, c := range cases {
		run.send(c.frame)
		if event := run.next(); event["type"] != "failed" || event["code"] != c.code {
			t.Fatalf("%s: got %v", c.frame, event)
		}
	}
	if len(share.opened) != 0 {
		t.Fatalf("opened %v", share.opened)
	}
	// A file that grows past the limit while being read is cut off.
	run.send(`{"type":"read","id":12,"path":"docs/grew.bin","max_bytes":4}`)
	if event := run.next(); event["code"] != "too_large" {
		t.Fatalf("got %v", event)
	}
}

func TestSMBFailsClosedWithoutAValidPeer(t *testing.T) {
	expired := peerStatus("100.64.0.2")
	for _, peer := range expired.Peer {
		peer.Expired = true
	}
	for name, status := range map[string]*ipnstate.Status{
		"absent":         readyStatus(),
		"expired":        expired,
		"not tailnet ip": peerStatus("192.168.1.10"),
	} {
		run := startSMB(t, newFakeShare(), status)
		if event := run.next(); event["type"] != "error" || event["code"] != "peer_unavailable" {
			t.Fatalf("%s: got %v", name, event)
		}
		if len(run.dialed) != 0 {
			t.Fatalf("%s: dialed %v", name, run.dialed)
		}
	}
}

func TestSMBRequestFramesAreStrict(t *testing.T) {
	for _, frame := range []string{
		`{"type":"write","id":1,"path":"a"}`,
		`{"type":"delete","id":1,"path":"a"}`,
		`{"type":"rename","id":1,"path":"a"}`,
		`{"type":"list","id":1,"path":"a","max_bytes":1}`,
		`{"type":"read","id":1,"path":"a"}`,
		`{"type":"heartbeat","path":"a"}`,
		`{"type":"list","id":1,"path":"a","address":"10.0.0.1"}`,
	} {
		run := startSMB(t, newFakeShare(), peerStatus("100.64.0.2"))
		run.ready()
		run.send(frame)
		if event := run.next(); event["type"] != "error" {
			t.Fatalf("%s accepted: %v", frame, event)
		}
	}
}

func TestListAndReadAreRefusedOutsideSMBMode(t *testing.T) {
	control := newControlSession(bufio.NewReader(strings.NewReader(`{"type":"list","id":1,"path":""}`+"\n")), fastBrokerConfig())
	control.start()
	select {
	case <-control.fatal:
	case <-time.After(time.Second):
		t.Fatal("list accepted by a non-SMB session")
	}
}

func TestStartFrameBindsSMBTargetToSMBMode(t *testing.T) {
	good := smbTarget{PeerID: "nas", Share: "team", Username: "reader"}
	if !good.valid() {
		t.Fatal("valid target refused")
	}
	for _, bad := range []smbTarget{
		{Share: "team", Username: "reader"},
		{PeerID: "nas", Share: `team\other`, Username: "reader"},
		{PeerID: "nas", Share: "..", Username: "reader"},
		{PeerID: "nas", Share: "team"},
	} {
		if bad.valid() {
			t.Fatalf("accepted %+v", bad)
		}
	}
}

// The adapter interface is the read-only guarantee: adding a method to it is the
// only way a write could be reached, and this fails when one is added.
func TestShareReaderExposesNoMutation(t *testing.T) {
	adapter := reflect.TypeOf((*shareReader)(nil)).Elem()
	var methods []string
	for index := range adapter.NumMethod() {
		methods = append(methods, adapter.Method(index).Name)
	}
	if !slices.Equal(methods, []string{"Close", "Lstat", "Open", "OpenChecked", "ReadDir", "ReadDirChecked", "ReleaseDirectories"}) {
		t.Fatalf("share methods %v", methods)
	}
}

func TestSMBSoleVisibleShare(t *testing.T) {
	for _, test := range []struct {
		name   string
		shares []string
		err    error
		want   error
	}{
		{"sole", []string{"team"}, nil, nil},
		{"case insensitive", []string{"TEAM"}, nil, nil},
		{"zero", nil, nil, errShareBoundaryUnverified},
		{"missing", []string{"other"}, nil, errShareBoundaryUnverified},
		{"multiple", []string{"team", "other"}, nil, errMultipleShares},
		{"admin share", []string{"team", "ADMIN$"}, nil, errMultipleShares},
		{"rpc share", []string{"team", "IPC$"}, nil, errMultipleShares},
		{"enumeration failed", []string{"team"}, errors.New("private server detail"), errShareBoundaryUnverified},
	} {
		t.Run(test.name, func(t *testing.T) {
			got := requireSoleShare(func() ([]string, error) { return test.shares, test.err }, "team")
			if !errors.Is(got, test.want) {
				t.Fatalf("got %v, want %v", got, test.want)
			}
		})
	}
}

func TestSMBMountFailureCodes(t *testing.T) {
	for _, err := range []error{errMultipleShares, errShareBoundaryUnverified, errWritableAccount, errWriteCheckFailed} {
		if got := mountFailureCode(err); got != err.Error() {
			t.Fatalf("got %q for %v", got, err)
		}
	}
	if got := mountFailureCode(errors.New("private server detail")); got != "smb_refused" {
		t.Fatal(got)
	}
	if got := mountFailureCode(fmt.Errorf("%w: private server detail", errWriteCheckFailed)); got != errWriteCheckFailed.Error() {
		t.Fatalf("exposed internal write-check detail: %q", got)
	}
}

func TestSMBRejectsPrefixConfiguration(t *testing.T) {
	var target smbTarget
	decoder := json.NewDecoder(strings.NewReader(`{"peer_id":"nas","share":"team","username":"reader","prefix":"docs"}`))
	decoder.DisallowUnknownFields()
	if err := decoder.Decode(&target); err == nil {
		t.Fatal("prefix accepted")
	}
}

func TestSMBListsWholeShareRoot(t *testing.T) {
	share := newFakeShare()
	share.listing[""] = []smbEntry{{Name: "docs", Dir: true}, {Name: "another-root-directory", Dir: true}}
	run := startSMB(t, share, peerStatus("100.64.0.2"))
	run.ready()
	run.send(`{"type":"list","id":1,"path":""}`)
	entries := run.next()
	if entries["type"] != "entries" || len(entries["entries"].([]any)) != 2 {
		t.Fatalf("root entries %v", entries)
	}
	if done := run.next(); done["type"] != "done" || done["truncated"] != false {
		t.Fatalf("root done %v", done)
	}
}

func TestSMBPathSegmentsMatchThePythonComponentRules(t *testing.T) {
	for _, invalid := range []string{"star*", "question?", `quote"`, "less<", "greater>", "pipe|", "trailing.", "trailing ", "slash/name", `back\slash`, "colon:"} {
		if validSegment(invalid) {
			t.Errorf("validSegment(%q) = true; want false", invalid)
		}
	}
	for _, valid := range []string{"plain", "two words", "café", "文件.txt"} {
		if !validSegment(valid) {
			t.Errorf("validSegment(%q) = false; want true", valid)
		}
	}
}

func TestEmitEntriesKeepsMaxLengthEscapedNamesUnderTheFrameCap(t *testing.T) {
	// 200 names at the segment limit, full of characters JSON HTML-escaping
	// inflates sixfold (#311): every frame must stay under the cap and every
	// name must arrive intact.
	name := strings.Repeat("<>&", 341) + "x"
	if len(name) != maxSegmentBytes {
		t.Fatalf("name is %d bytes; want %d", len(name), maxSegmentBytes)
	}
	entries := make([]smbEntry, entriesPerFrame)
	for i := range entries {
		entries[i] = smbEntry{Name: name, Size: int64(i)}
	}
	var out strings.Builder
	if err := emitEntries(newEventWriter(&out), 7, entries); err != nil {
		t.Fatal(err)
	}
	seen := 0
	for _, line := range strings.Split(strings.TrimSuffix(out.String(), "\n"), "\n") {
		if len(line)+1 > maxFrameBytes {
			t.Fatalf("frame is %d bytes; cap is %d", len(line)+1, maxFrameBytes)
		}
		var event smbEntriesEvent
		if err := json.Unmarshal([]byte(line), &event); err != nil {
			t.Fatal(err)
		}
		for _, entry := range event.Entries {
			if entry.Name != name {
				t.Fatalf("name arrived altered: %q", entry.Name[:16])
			}
			seen++
		}
	}
	if seen != entriesPerFrame {
		t.Fatalf("saw %d entries; want %d", seen, entriesPerFrame)
	}
}
