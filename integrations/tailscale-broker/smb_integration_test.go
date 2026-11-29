//go:build smbintegration

package main

import (
	"context"
	"io"
	"net"
	"testing"
	"time"
)

// Runs the real go-smb2 adapter against the throwaway Samba container that
// testdata/samba/run.sh starts on loopback with synthetic files.
func TestSambaShareThroughTheReadOnlyAdapter(t *testing.T) {
	ctx, cancel := context.WithTimeout(context.Background(), 30*time.Second)
	defer cancel()
	conn, err := (&net.Dialer{}).DialContext(ctx, "tcp", "127.0.0.1:14450")
	if err != nil {
		t.Fatal(err)
	}
	defer conn.Close()
	share, err := mountShare(ctx, conn, smbTarget{Share: "team", Username: "reader", Password: "synthetic-password"})
	if err != nil {
		t.Fatal(err)
	}
	defer share.Close()

	entries, err := share.ReadDir(ctx, "docs", 100)
	if err != nil || len(entries) < 2 {
		t.Fatalf("entries=%v err=%v", entries, err)
	}
	file, err := share.Open(ctx, `docs\Zażółć 文件.txt`)
	if err != nil {
		t.Fatal(err)
	}
	defer file.Close()
	content, err := io.ReadAll(file)
	if err != nil || string(content) != "synthetic\n" {
		t.Fatalf("content=%q err=%v", content, err)
	}
	// Samba reports the server-side link as a reparse point, or hides it.
	if link, err := share.Lstat(ctx, `docs\link`); err == nil && !link.Reparse && link.Dir {
		t.Fatalf("a symlink looked like a directory: %+v", link)
	}
	if _, err := share.Lstat(ctx, `docs\absent`); err != errNotFound {
		t.Fatalf("absent file: %v", err)
	}
}
