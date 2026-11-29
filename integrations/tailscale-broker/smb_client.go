package main

import (
	"context"
	"errors"
	"io"
	"net"
	"os"

	"github.com/hirochachacha/go-smb2"
)

const fileAttributeReparsePoint = 0x400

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
	share, err := session.WithContext(ctx).Mount(target.Share)
	if err != nil {
		_ = session.Logoff()
		return nil, errors.New("smb share unavailable")
	}
	return &smbShare{session: session, share: share}, nil
}

type smbShare struct {
	session *smb2.Session
	share   *smb2.Share
}

func toEntry(info os.FileInfo) smbEntry {
	reparse := info.Mode()&os.ModeSymlink != 0
	if stat, ok := info.Sys().(*smb2.FileStat); ok {
		reparse = reparse || stat.FileAttributes&fileAttributeReparsePoint != 0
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

func (s *smbShare) Lstat(ctx context.Context, path string) (smbEntry, error) {
	info, err := s.share.WithContext(ctx).Lstat(path)
	if err != nil {
		return smbEntry{}, controlled(err)
	}
	return toEntry(info), nil
}

func (s *smbShare) ReadDir(ctx context.Context, path string, limit int) ([]smbEntry, error) {
	if path == "" {
		path = "."
	}
	directory, err := s.share.WithContext(ctx).Open(path)
	if err != nil {
		return nil, controlled(err)
	}
	defer directory.Close()
	entries := make([]smbEntry, 0)
	for len(entries) < limit {
		page, err := directory.Readdir(min(entriesPerFrame, limit-len(entries)))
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
	return entries, nil
}

func (s *smbShare) Open(ctx context.Context, path string) (io.ReadCloser, error) {
	file, err := s.share.WithContext(ctx).Open(path)
	if err != nil {
		return nil, controlled(err)
	}
	return file, nil
}

func (s *smbShare) Close() error {
	_ = s.share.Umount()
	return s.session.Logoff()
}
