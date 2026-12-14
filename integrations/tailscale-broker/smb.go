package main

import (
	"context"
	"encoding/base64"
	"errors"
	"io"
	"net"
	"net/netip"
	"os"
	"strings"
	"time"
	"unicode/utf8"

	"tailscale.com/ipn/ipnstate"
	"tailscale.com/net/tsaddr"
)

// smbPort is the only port this broker dials. No frame can name another.
const smbPort = 445

const (
	maxPathBytes     = 4096
	maxSegmentBytes  = 1024
	maxPathDepth     = 64
	maxDirEntries    = 10_000
	entriesPerFrame  = 200
	readChunkBytes   = 256 << 10
	maxLoginBytes    = 1024
	maxReadByteLimit = 2 << 30
)

var (
	errPathRefused = errors.New("refused")
	errNotFound    = errors.New("not_found")
	errTooLarge    = errors.New("too_large")
	errReadFailed  = errors.New("io_failed")
)

// smbTarget is fixed by the start frame. Requests afterwards carry only a path
// relative to the whole share root.
type smbTarget struct {
	PeerID   string `json:"peer_id"`
	Share    string `json:"share"`
	Username string `json:"username"`
	Password string `json:"password"`
	Domain   string `json:"domain"`
}

type smbEntry struct {
	Name     string `json:"name"`
	Dir      bool   `json:"dir"`
	Reparse  bool   `json:"reparse"`
	Size     int64  `json:"size"`
	Modified int64  `json:"modified_ns"`
	fileID   int64
	attrs    uint32
}

// shareReader is the whole of what this process can ask a file server for. It has
// no method that creates, writes, renames or removes, so no frame can reach one.
type shareReader interface {
	Lstat(ctx context.Context, path string) (smbEntry, error)
	ReadDir(ctx context.Context, path string, limit int) ([]smbEntry, error)
	ReadDirChecked(ctx context.Context, path string, limit int, expected smbEntry) ([]smbEntry, error)
	Open(ctx context.Context, path string) (io.ReadCloser, error)
	OpenChecked(ctx context.Context, path string, expected smbEntry) (io.ReadCloser, error)
	ReleaseDirectories()
	Close() error
}

type shareMounter func(ctx context.Context, conn net.Conn, target smbTarget) (shareReader, error)

type smbReadyEvent struct {
	Type string `json:"type"`
}

type smbEntriesEvent struct {
	Type    string     `json:"type"`
	ID      uint64     `json:"id"`
	Entries []smbEntry `json:"entries"`
}

type smbDataEvent struct {
	Type string `json:"type"`
	ID   uint64 `json:"id"`
	Data string `json:"data"`
}

type smbDoneEvent struct {
	Type      string `json:"type"`
	ID        uint64 `json:"id"`
	Truncated bool   `json:"truncated"`
}

type smbFailedEvent struct {
	Type string `json:"type"`
	ID   uint64 `json:"id"`
	Code string `json:"code"`
}

type smbRequest struct {
	kind     string
	id       uint64
	path     string
	maxBytes int64
}

func validShare(share string) bool {
	return validSegment(share) && !strings.ContainsAny(share, "/*?\"<>|")
}

func validSegment(segment string) bool {
	if segment == "" || segment == "." || segment == ".." || len(segment) > maxSegmentBytes || !utf8.ValidString(segment) {
		return false
	}
	for _, r := range segment {
		if r < 0x20 || r == 0x7f || strings.ContainsRune(`/\\:*?"<>|`, r) {
			return false
		}
	}
	return !strings.HasSuffix(segment, ".") && !strings.HasSuffix(segment, " ")
}

// splitPath accepts "" as the root and otherwise "/"-separated safe segments.
func splitPath(path string) ([]string, error) {
	if path == "" {
		return nil, nil
	}
	if len(path) > maxPathBytes {
		return nil, errPathRefused
	}
	segments := strings.Split(path, "/")
	if len(segments) > maxPathDepth {
		return nil, errPathRefused
	}
	for _, segment := range segments {
		if !validSegment(segment) {
			return nil, errPathRefused
		}
	}
	return segments, nil
}

func (target smbTarget) valid() bool {
	if target.PeerID == "" || !validShare(target.Share) || target.Username == "" {
		return false
	}
	if len(target.Username) > maxLoginBytes || len(target.Password) > maxLoginBytes || len(target.Domain) > maxLoginBytes {
		return false
	}
	return true
}

// peerAddress is the only source of a dial destination: a Tailscale address that
// the live netmap gives the selected peer.
func peerAddress(status *ipnstate.Status, peerID string) (netip.Addr, bool) {
	address, _, ok := peerEndpoint(status, peerID)
	return address, ok
}

// peerEndpoint is peerAddress with the peer's DNS name from the same live
// netmap entry - the name HTTPS verifies against, never a caller-supplied one.
func peerEndpoint(status *ipnstate.Status, peerID string) (netip.Addr, string, bool) {
	if !authenticatedStatus(status) {
		return netip.Addr{}, "", false
	}
	for _, peer := range status.Peer {
		if peer == nil || string(peer.ID) != peerID || peer.Expired {
			continue
		}
		var chosen netip.Addr
		for _, address := range peer.TailscaleIPs {
			if !tsaddr.IsTailscaleIP(address) {
				continue
			}
			if !chosen.IsValid() || address.Is4() {
				chosen = address
			}
		}
		return chosen, peer.DNSName, chosen.IsValid()
	}
	return netip.Addr{}, "", false
}

type smbSession struct {
	node    tailnetNode
	share   shareReader
	peerID  string
	address netip.Addr
	writer  *eventWriter
	config  brokerConfig
}

// resolve rejects reported reparse points and unsafe path segments. SMB servers
// can hide links; these checks do not guarantee client-side link confinement.
func (s *smbSession) resolve(ctx context.Context, path string) (string, smbEntry, error) {
	segments, err := splitPath(path)
	if err != nil {
		return "", smbEntry{}, err
	}
	current := ""
	entry, err := s.share.Lstat(ctx, "")
	if err != nil {
		return "", smbEntry{}, err
	}
	if entry.Reparse || !entry.Dir {
		return "", smbEntry{}, errPathRefused
	}
	for _, segment := range segments {
		if !entry.Dir {
			return "", smbEntry{}, errPathRefused
		}
		if current != "" {
			current += `\`
		}
		current += segment
		entry, err = s.share.Lstat(ctx, current)
		if err != nil {
			return "", smbEntry{}, err
		}
		if entry.Reparse {
			return "", smbEntry{}, errPathRefused
		}
	}
	return current, entry, nil
}

func (s *smbSession) stillPinned() bool {
	status, err := getStatus(s.node, s.config)
	if err != nil {
		return false
	}
	address, ok := peerAddress(status, s.peerID)
	return ok && address == s.address
}

// emitEntries pages a listing by encoded size as well as count, so no frame
// exceeds maxFrameBytes however long or escape-heavy the names are (#311).
func emitEntries(writer *eventWriter, id uint64, entries []smbEntry) error {
	overhead, err := encodeEvent(smbEntriesEvent{Type: "entries", ID: id, Entries: []smbEntry{}})
	if err != nil {
		return errors.New("event encoding failed")
	}
	start := 0
	for start < len(entries) {
		size := len(overhead) + 1 // the frame newline emit appends
		end := start
		for end < len(entries) && end-start < entriesPerFrame {
			encoded, err := encodeEvent(entries[end])
			if err != nil {
				return errors.New("event encoding failed")
			}
			if end > start && size+len(encoded)+1 > maxFrameBytes {
				break
			}
			size += len(encoded) + 1 // the comma or closing bracket after it
			end++
		}
		if err := writer.emit(smbEntriesEvent{Type: "entries", ID: id, Entries: entries[start:end]}); err != nil {
			return err
		}
		start = end
	}
	return nil
}

func (s *smbSession) list(ctx context.Context, request smbRequest) error {
	defer s.share.ReleaseDirectories()
	path, entry, err := s.resolve(ctx, request.path)
	if err != nil {
		return s.fail(request, err)
	}
	if !entry.Dir {
		return s.fail(request, errPathRefused)
	}
	entries, err := s.share.ReadDirChecked(ctx, path, maxDirEntries+1, entry)
	if err != nil {
		return s.fail(request, err)
	}
	truncated := len(entries) > maxDirEntries
	if truncated {
		entries = entries[:maxDirEntries]
	}
	safe := make([]smbEntry, 0, len(entries))
	for _, candidate := range entries {
		if candidate.Name == "." || candidate.Name == ".." {
			continue
		}
		// A name this broker would refuse to open makes the listing partial.
		if !validSegment(candidate.Name) {
			truncated = true
			continue
		}
		safe = append(safe, candidate)
	}
	if err := emitEntries(s.writer, request.id, safe); err != nil {
		return err
	}
	return s.writer.emit(smbDoneEvent{Type: "done", ID: request.id, Truncated: truncated})
}

func (s *smbSession) read(ctx context.Context, request smbRequest) error {
	defer s.share.ReleaseDirectories()
	path, entry, err := s.resolve(ctx, request.path)
	if err != nil {
		return s.fail(request, err)
	}
	if entry.Dir || path == "" {
		return s.fail(request, errPathRefused)
	}
	if entry.Size > request.maxBytes {
		return s.fail(request, errTooLarge)
	}
	file, err := s.share.OpenChecked(ctx, path, entry)
	if err != nil {
		return s.fail(request, err)
	}
	defer file.Close()
	buffer := make([]byte, readChunkBytes)
	var total int64
	for {
		n, err := file.Read(buffer)
		total += int64(n)
		if total > request.maxBytes {
			return s.fail(request, errTooLarge)
		}
		if n > 0 {
			encoded := base64.StdEncoding.EncodeToString(buffer[:n])
			if emitErr := s.writer.emit(smbDataEvent{Type: "data", ID: request.id, Data: encoded}); emitErr != nil {
				return emitErr
			}
		}
		if errors.Is(err, io.EOF) {
			return s.writer.emit(smbDoneEvent{Type: "done", ID: request.id})
		}
		if err != nil {
			return s.fail(request, errReadFailed)
		}
	}
}

// fail reports one of four fixed codes; a server's own message never leaves.
func (s *smbSession) fail(request smbRequest, err error) error {
	code := errReadFailed.Error()
	switch {
	case errors.Is(err, errPathRefused):
		code = errPathRefused.Error()
	case errors.Is(err, errTooLarge):
		code = errTooLarge.Error()
	case errors.Is(err, errNotFound), errors.Is(err, os.ErrNotExist):
		code = errNotFound.Error()
	}
	return s.writer.emit(smbFailedEvent{Type: "failed", ID: request.id, Code: code})
}

// serveSMB waits for the restored node, connects to the pinned peer and then
// answers one list or read request at a time. It returns the completion reason,
// or an error code from the fixed set the parent accepts.
func serveSMB(
	target smbTarget,
	node tailnetNode,
	mount shareMounter,
	control *controlSession,
	writer *eventWriter,
	config brokerConfig,
) (string, string) {
	var address netip.Addr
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
		if found, ok := peerAddress(status, target.PeerID); ok {
			address = found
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

	connectCtx, connectCancel := context.WithTimeout(ctx, config.smbConnectTimeout)
	defer connectCancel()
	conn, err := node.Dial(connectCtx, "tcp", netip.AddrPortFrom(address, smbPort).String())
	if err != nil {
		return "", "smb_unreachable"
	}
	defer conn.Close()
	share, err := mount(connectCtx, conn, target)
	if err != nil {
		return "", mountFailureCode(err)
	}
	defer share.Close()

	session := &smbSession{
		node: node, share: share, peerID: target.PeerID,
		address: address, writer: writer, config: config,
	}
	if err := writer.emit(smbReadyEvent{Type: "smb_ready"}); err != nil {
		return "", "status_unavailable"
	}
	for {
		select {
		case <-control.fatal:
			return "", control.failureCode()
		case <-control.stop:
			return "stopped", ""
		case request := <-control.requests:
			if !session.stillPinned() {
				return "", "peer_unavailable"
			}
			opCtx, opCancel := context.WithTimeout(ctx, config.smbRequestTimeout)
			// A blocked socket read ignores the context, so the deadline is set too.
			_ = conn.SetDeadline(time.Now().Add(config.smbRequestTimeout))
			var err error
			if request.kind == "list" {
				err = session.list(opCtx, request)
			} else {
				err = session.read(opCtx, request)
			}
			opCancel()
			_ = conn.SetDeadline(time.Time{})
			if err != nil {
				return "", "status_unavailable"
			}
		}
	}
}
