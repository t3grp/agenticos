package main

import (
	"context"
	"errors"
	"fmt"
	"io"
	"net"
	"os"
	"strings"
	"time"

	"github.com/hirochachacha/go-smb2"
)

const fileAttributeReparsePoint = 0x400

var (
	errMultipleShares          = errors.New("smb_multiple_shares")
	errShareBoundaryUnverified = errors.New("smb_share_boundary_unverified")
	errWritableAccount         = errors.New("smb_writable_account")
	errWriteCheckFailed        = errors.New("smb_write_check_failed")
)

func requireSoleShare(list func() ([]string, error), configured string) error {
	names, err := list()
	if err != nil {
		return errShareBoundaryUnverified
	}
	if len(names) > 1 {
		return errMultipleShares
	}
	if len(names) != 1 || !strings.EqualFold(names[0], configured) {
		return errShareBoundaryUnverified
	}
	return nil
}

func mountFailureCode(err error) string {
	for _, known := range []error{errMultipleShares, errShareBoundaryUnverified, errWritableAccount, errWriteCheckFailed} {
		if errors.Is(err, known) {
			return known.Error()
		}
	}
	return "smb_refused"
}

// mountShare is the only code that holds a go-smb2 handle. The library follows
// no DFS referral, and nothing here calls a method that changes the server.
func mountShare(ctx context.Context, conn net.Conn, target smbTarget) (shareReader, error) {
	dialer := &smb2.Dialer{Initiator: &smb2.NTLMInitiator{
		User:     target.Username,
		Password: target.Password,
		Domain:   target.Domain,
	}}
	session, err := dialer.DialContext(ctx, conn)
	if err != nil {
		return nil, errors.New("smb authentication failed")
	}
	if err := requireSoleShare(session.WithContext(ctx).ListSharenames, target.Share); err != nil {
		_ = session.WithContext(ctx).Logoff()
		return nil, err
	}
	share, err := session.WithContext(ctx).Mount(target.Share)
	if err != nil {
		_ = session.Logoff()
		return nil, errors.New("smb share unavailable")
	}
	readOnly, err := share.WithContext(ctx).VerifyRootReadOnly()
	if err != nil || !readOnly {
		_ = share.WithContext(ctx).Umount()
		_ = session.WithContext(ctx).Logoff()
		if err != nil {
			// The broker exposes only mountFailureCode's fixed code. Preserve the
			// cause here so the synthetic Samba test can diagnose server statuses.
			return nil, fmt.Errorf("%w: %w", errWriteCheckFailed, err)
		}
		return nil, errWritableAccount
	}
	return &smbShare{session: session, share: share, dirs: make(map[string]checkedDirectory)}, nil
}

type smbShare struct {
	session *smb2.Session
	share   *smb2.Share
	dirs    map[string]checkedDirectory
}

func toEntry(info os.FileInfo) smbEntry {
	reparse := info.Mode()&os.ModeSymlink != 0
	if stat, ok := info.Sys().(*smb2.FileStat); ok {
		reparse = reparse || stat.FileAttributes&fileAttributeReparsePoint != 0
		return smbEntry{Name: info.Name(), Dir: info.IsDir(), Reparse: reparse, Size: info.Size(), Modified: info.ModTime().UnixNano(), fileID: stat.IndexNumber, attrs: stat.FileAttributes}
	}
	return smbEntry{
		Name:     info.Name(),
		Dir:      info.IsDir(),
		Reparse:  reparse,
		Size:     info.Size(),
		Modified: info.ModTime().UnixNano(),
	}
}

func controlled(err error) error {
	if errors.Is(err, os.ErrNotExist) {
		return errNotFound
	}
	return errReadFailed
}

// smbShare is owned by the serial request loop. No handle operation overlaps
// SetContext. SMB2 paths are share-relative, not relative to a held directory.
// Deny-write/delete sharing protects against SMB clients; no-follow path checks
// are best-effort defense in depth. Server ACLs and wide-links policy enforce
// the share boundary.
type checkedDirectory struct {
	file     *smb2.File
	baseline smbEntry
}

func smbName(path string) string {
	if path == "" {
		return "."
	}
	return path
}

func sameObject(actual, expected smbEntry) bool {
	return !actual.Reparse && actual.fileID != 0 && actual.fileID == expected.fileID && actual.attrs == expected.attrs && actual.Dir == expected.Dir
}

func checkHandle(ctx context.Context, file *smb2.File, expected smbEntry) error {
	file.SetContext(ctx)
	info, err := file.Stat()
	if err != nil {
		return controlled(err)
	}
	if !sameObject(toEntry(info), expected) {
		return errPathRefused
	}
	return nil
}

func (s *smbShare) checkDirectories(ctx context.Context) error {
	for name, directory := range s.dirs {
		if err := checkHandle(ctx, directory.file, directory.baseline); err != nil {
			return err
		}
		// The held handle alone still names the old object after a server-local rename.
		current, err := s.share.WithContext(ctx).OpenReadOnlyNoFollow(name, true)
		if err != nil {
			return controlled(err)
		}
		err = checkHandle(ctx, current, directory.baseline)
		closeErr := current.Close()
		if err != nil {
			return err
		}
		if closeErr != nil {
			return controlled(closeErr)
		}
	}
	return nil
}

// checkReadPath verifies that the held file remains reachable at its requested
// share-relative path. A directory can be replaced safely when the same file
// remains reachable inside the share (for example through an in-share hard
// link); a reparse point or different final file is refused. This is best-effort
// defense in depth; server ACLs and wide-links policy enforce confinement.
func (s *smbShare) checkReadPath(ctx context.Context, path string, expected smbEntry) error {
	segments, err := splitPath(strings.ReplaceAll(path, `\`, "/"))
	if err != nil || len(segments) == 0 {
		return errPathRefused
	}
	for i := 1; i < len(segments); i++ {
		name := strings.Join(segments[:i], `\`)
		directory, err := s.share.WithContext(ctx).OpenReadOnlyNoFollow(name, true)
		if err != nil {
			return controlled(err)
		}
		info, err := directory.Stat()
		if err != nil {
			_ = directory.Close()
			return controlled(err)
		}
		entry := toEntry(info)
		if entry.Reparse || !entry.Dir || entry.fileID == 0 {
			_ = directory.Close()
			return errPathRefused
		}
		if err := directory.Close(); err != nil {
			return controlled(err)
		}
	}
	file, err := s.share.WithContext(ctx).OpenReadOnlyNoFollow(path, false)
	if err != nil {
		return controlled(err)
	}
	checkErr := checkHandle(ctx, file, expected)
	closeErr := file.Close()
	if checkErr != nil {
		return checkErr
	}
	if closeErr != nil {
		return controlled(closeErr)
	}
	return nil
}

func (s *smbShare) Lstat(ctx context.Context, path string) (smbEntry, error) {
	name := smbName(path)
	if err := s.checkDirectories(ctx); err != nil {
		return smbEntry{}, err
	}
	if directory, ok := s.dirs[name]; ok {
		return directory.baseline, nil
	}
	// The relative path is bounded by maxPathDepth; include root.
	if len(s.dirs) >= maxPathDepth+1 {
		return smbEntry{}, errPathRefused
	}
	file, err := s.share.WithContext(ctx).OpenReadOnlyNoFollow(name, false)
	if err != nil {
		return smbEntry{}, controlled(err)
	}
	info, err := file.Stat()
	if err != nil {
		_ = file.Close()
		return smbEntry{}, controlled(err)
	}
	entry := toEntry(info)
	if entry.Reparse || entry.fileID == 0 {
		_ = file.Close()
		return smbEntry{}, errPathRefused
	}
	if err := s.checkDirectories(ctx); err != nil {
		_ = file.Close()
		return smbEntry{}, err
	}
	if entry.Dir {
		s.dirs[name] = checkedDirectory{file, entry}
	} else if err := file.Close(); err != nil {
		return smbEntry{}, controlled(err)
	}
	return entry, nil
}

func (s *smbShare) ReadDir(ctx context.Context, path string, limit int) ([]smbEntry, error) {
	expected, err := s.Lstat(ctx, path)
	if err != nil {
		return nil, err
	}
	return s.ReadDirChecked(ctx, path, limit, expected)
}

func (s *smbShare) ReadDirChecked(ctx context.Context, path string, limit int, expected smbEntry) ([]smbEntry, error) {
	anchor, ok := s.dirs[smbName(path)]
	if !ok || !expected.Dir || !sameObject(anchor.baseline, expected) {
		return nil, errPathRefused
	}
	if err := s.checkDirectories(ctx); err != nil {
		return nil, err
	}
	entries := make([]smbEntry, 0)
	for len(entries) < limit {
		page, err := anchor.file.Readdir(min(entriesPerFrame, limit-len(entries)))
		for _, info := range page {
			entries = append(entries, toEntry(info))
		}
		if errors.Is(err, io.EOF) || (err == nil && len(page) == 0) {
			break
		}
		if err != nil {
			return nil, controlled(err)
		}
	}
	if err := s.checkDirectories(ctx); err != nil {
		return nil, err
	}
	return entries, nil
}

func (s *smbShare) Open(ctx context.Context, path string) (io.ReadCloser, error) {
	expected, err := s.Lstat(ctx, path)
	if err != nil {
		return nil, err
	}
	return s.OpenChecked(ctx, path, expected)
}

func (s *smbShare) OpenChecked(ctx context.Context, path string, expected smbEntry) (io.ReadCloser, error) {
	if expected.Dir || expected.Reparse {
		return nil, errPathRefused
	}
	if err := s.checkDirectories(ctx); err != nil {
		return nil, err
	}
	file, err := s.share.WithContext(ctx).OpenReadOnlyNoFollow(path, false)
	if err != nil {
		return nil, controlled(err)
	}
	if err := checkHandle(ctx, file, expected); err != nil {
		_ = file.Close()
		return nil, err
	}
	if err := s.checkDirectories(ctx); err != nil {
		_ = file.Close()
		return nil, err
	}
	return &checkedReader{
		read:          file.Read,
		close:         file.Close,
		checkFile:     func() error { return checkHandle(ctx, file, expected) },
		checkLocation: func() error { return s.checkReadPath(ctx, path, expected) },
	}, nil
}

type checkedReader struct {
	read               func([]byte) (int, error)
	close              func() error
	checkFile          func() error
	checkLocation      func() error
	bytesSinceDirCheck int64
}

func (r *checkedReader) Read(p []byte) (int, error) {
	if err := r.checkFile(); err != nil {
		return 0, err
	}
	n, err := r.read(p)
	if checkErr := r.checkFile(); checkErr != nil {
		return 0, checkErr
	}
	r.bytesSinceDirCheck += int64(n)
	if err == io.EOF || r.bytesSinceDirCheck >= 8<<20 {
		if checkErr := r.checkLocation(); checkErr != nil {
			return 0, checkErr
		}
		r.bytesSinceDirCheck = 0
	}
	return n, err
}
func (r *checkedReader) Close() error { return r.close() }

// ReleaseDirectories ends request ownership, including on resolve failure.
// A fresh bounded cleanup context avoids retaining canceled request contexts.
func (s *smbShare) ReleaseDirectories() {
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	// Children first; no further opens occur during cleanup.
	for len(s.dirs) > 0 {
		deepest := ""
		for name := range s.dirs {
			if deepest == "" || strings.Count(name, `\`) > strings.Count(deepest, `\`) {
				deepest = name
			}
		}
		directory := s.dirs[deepest]
		directory.file.SetContext(ctx)
		_ = directory.file.Close()
		delete(s.dirs, deepest)
	}
}

func (s *smbShare) Close() error {
	s.ReleaseDirectories()
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	_ = s.share.WithContext(ctx).Umount()
	return s.session.WithContext(ctx).Logoff()
}
