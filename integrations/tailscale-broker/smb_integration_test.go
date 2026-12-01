//go:build smbintegration

package main

import (
	"context"
	"errors"
	"fmt"
	"io"
	"net"
	"os"
	"os/exec"
	"strings"
	"testing"
	"time"

	"github.com/hirochachacha/go-smb2"
)

func mountFailureDetails(err error) string {
	parts := []string{
		fmt.Sprintf("code=%s", mountFailureCode(err)),
		fmt.Sprintf("type=%T", err),
		fmt.Sprintf("permission=%t", errors.Is(err, os.ErrPermission)),
		fmt.Sprintf("chain=%+v", err),
	}
	var responseErr *smb2.ResponseError
	if errors.As(err, &responseErr) {
		parts = append(parts, fmt.Sprintf("ntstatus=0x%08x", responseErr.Code))
	}
	var pathErr *os.PathError
	if errors.As(err, &pathErr) {
		parts = append(parts, fmt.Sprintf("path-error=%s %q cause=%T", pathErr.Op, pathErr.Path, pathErr.Err))
	}
	return strings.Join(parts, "; ")
}

func failSMBMount(t *testing.T, err error) {
	t.Helper()
	t.Fatalf("SMB mount failed: %s", mountFailureDetails(err))
}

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
	share, err := mountShare(ctx, conn, smbTarget{
		Share: "team", Username: "reader", Password: "synthetic-password", Domain: "WORKGROUP",
	})
	if err != nil {
		failSMBMount(t, err)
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

// Mutations run inside the disposable fixture, bypassing SMB share locks. This
// makes the directory-replacement window deterministic, without production hooks.
func fixtureMutation(t *testing.T, script string) {
	t.Helper()
	container := os.Getenv("SMB_TEST_CONTAINER")
	if container == "" {
		t.Fatal("SMB_TEST_CONTAINER must name the disposable fixture")
	}
	if output, err := exec.Command("docker", "exec", container, "sh", "-ec", script).CombinedOutput(); err != nil {
		t.Fatalf("fixture mutation: %v %s", err, output)
	}
}

func fixtureShare(t *testing.T) (*smbShare, context.Context) {
	t.Helper()
	ctx, cancel := context.WithTimeout(context.Background(), 20*time.Second)
	conn, err := (&net.Dialer{}).DialContext(ctx, "tcp", "127.0.0.1:14450")
	if err != nil {
		cancel()
		t.Fatal(err)
	}
	share, err := mountShare(ctx, conn, smbTarget{
		Share: "team", Username: "reader", Password: "synthetic-password", Domain: "WORKGROUP",
	})
	if err != nil {
		conn.Close()
		cancel()
		failSMBMount(t, err)
	}
	t.Cleanup(func() { share.Close(); conn.Close(); cancel() })
	return share.(*smbShare), ctx
}

func TestSambaRejectsLinksOutsideTheShare(t *testing.T) {
	// The server enforces wide links = no. This checks that contract, not a
	// client-only link guarantee. Links within the whole share are not escapes.
	for _, path := range []string{"docs/link/secret.txt", "docs/file-link"} {
		t.Run(path, func(t *testing.T) {
			share, ctx := fixtureShare(t)
			session := &smbSession{share: share}
			if _, _, err := session.resolve(ctx, path); err == nil {
				t.Fatal("server allowed a link outside the share")
			}
		})
	}
}

func TestSambaDirectorySwapAfterCheck(t *testing.T) {
	for _, operation := range []string{"read", "list", "link", "during-read", "during-read-outside", "final-link", "final-replace"} {
		t.Run(operation, func(t *testing.T) {
			fixtureMutation(t, "rm -rf /srv/team/race /srv/team/race-old; mkdir -p /srv/team/race; printf safe > /srv/team/race/file.txt")
			share, ctx := fixtureShare(t)
			session := &smbSession{share: share}
			path := "race/file.txt"
			if operation == "list" {
				path = "race"
			}
			wire, baseline, err := session.resolve(ctx, path)
			if err != nil {
				t.Fatal(err)
			}
			var reader io.ReadCloser
			if operation == "during-read" || operation == "during-read-outside" {
				reader, err = share.OpenChecked(ctx, wire, baseline)
				if err != nil {
					t.Fatal(err)
				}
				defer reader.Close()
			}
			if operation == "final-link" {
				fixtureMutation(t, "mv /srv/team/race/file.txt /srv/team/race/old.txt; ln -s /srv/outside/secret.txt /srv/team/race/file.txt")
			} else if operation == "final-replace" {
				fixtureMutation(t, "mv /srv/team/race/file.txt /srv/team/race/old.txt; printf changed > /srv/team/race/file.txt")
			} else if operation == "during-read-outside" {
				fixtureMutation(t, "mv /srv/team/race /srv/team/race-old; ln -s /srv/outside /srv/team/race")
			} else if operation == "link" {
				fixtureMutation(t, "mv /srv/team/race /srv/team/race-old; ln -s /srv/outside /srv/team/race")
			} else {
				// Recreate the parent with a hard link to the same in-share file.
				fixtureMutation(t, "mv /srv/team/race /srv/team/race-old; mkdir /srv/team/race; ln /srv/team/race-old/file.txt /srv/team/race/file.txt")
			}
			if operation == "list" {
				entries, err := share.ReadDirChecked(ctx, wire, 100, baseline)
				if err == nil || len(entries) != 0 {
					t.Fatalf("replacement listed: %v %v", entries, err)
				}
			} else if operation == "during-read" {
				content, err := io.ReadAll(reader)
				if err != nil || string(content) != "safe" {
					t.Fatalf("safe in-share replacement read: %q %v", content, err)
				}
			} else if operation == "during-read-outside" {
				content, err := io.ReadAll(reader)
				if err == nil || strings.Contains(string(content), "outside") {
					t.Fatalf("outside-share replacement read: %q %v", content, err)
				}
			} else {
				file, err := share.OpenChecked(ctx, wire, baseline)
				if file != nil {
					file.Close()
				}
				if err == nil {
					t.Fatal("replacement opened")
				}
			}
		})
	}
}

func TestSambaRetainedHandleContextAndRelease(t *testing.T) {
	share, ctx := fixtureShare(t)
	first, cancel := context.WithCancel(ctx)
	baseline, err := share.Lstat(first, "docs")
	if err != nil {
		t.Fatal(err)
	}
	cancel()
	entries, err := share.ReadDirChecked(ctx, "docs", 100, baseline)
	if err != nil || len(entries) == 0 {
		t.Fatalf("retained handle after cancel: %v", err)
	}
	share.ReleaseDirectories()
	if len(share.dirs) != 0 {
		t.Fatal("directory handles retained after request")
	}
	entries, err = share.ReadDir(ctx, "docs", 100)
	if err != nil || len(entries) == 0 {
		t.Fatalf("second listing: %v", err)
	}
}
