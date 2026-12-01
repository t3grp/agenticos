package smb2

import (
	"errors"
	"fmt"
	"os"
	"strings"
	"testing"
	"time"
)

func TestShareWriteOperationsAreRefusedBeforeNetworkIO(t *testing.T) {
	share := &Share{}
	checks := []struct {
		name string
		call func() error
	}{
		{name: "create", call: func() error { _, err := share.Create("file"); return err }},
		{name: "mkdir", call: func() error { return share.Mkdir("dir", 0o700) }},
		{name: "remove", call: func() error { return share.Remove("file") }},
		{name: "rename", call: func() error { return share.Rename("old", "new") }},
		{name: "symlink", call: func() error { return share.Symlink("target", "link") }},
		{name: "truncate", call: func() error { return share.Truncate("file", 1) }},
		{name: "chtimes", call: func() error { return share.Chtimes("file", time.Time{}, time.Time{}) }},
		{name: "chmod", call: func() error { return share.Chmod("file", 0o600) }},
		{name: "writefile", call: func() error { return share.WriteFile("file", []byte("x"), 0o600) }},
	}
	for _, check := range checks {
		t.Run(check.name, func(t *testing.T) {
			if err := check.call(); !errors.Is(err, errReadOnly) {
				t.Fatalf("got %v, want %v", err, errReadOnly)
			}
		})
	}
}

func TestOpenFileRefusesEveryWriteOrCreateFlag(t *testing.T) {
	share := &Share{}
	for _, flag := range []int{
		os.O_WRONLY,
		os.O_RDWR,
		os.O_CREATE,
		os.O_EXCL,
		os.O_APPEND,
		os.O_TRUNC,
		os.O_CREATE | os.O_RDWR,
	} {
		t.Run(osFlagsName(flag), func(t *testing.T) {
			if _, err := share.OpenFile("file", flag, 0o600); !errors.Is(err, errReadOnly) {
				t.Fatalf("got %v, want %v", err, errReadOnly)
			}
		})
	}
}

func TestFileWriteOperationsAreRefused(t *testing.T) {
	share := &Share{}
	file := &File{name: "file", fs: share}
	destination := &File{name: "destination", fs: share}
	otherShareDestination := &File{name: "destination", fs: &Share{}}
	checks := []struct {
		name string
		call func() error
	}{
		{name: "write", call: func() error { _, err := file.Write([]byte("x")); return err }},
		{name: "writeat", call: func() error { _, err := file.WriteAt([]byte("x"), 0); return err }},
		{name: "readfrom", call: func() error { _, err := file.ReadFrom(strings.NewReader("x")); return err }},
		{name: "truncate", call: func() error { return file.Truncate(1) }},
		{name: "chmod", call: func() error { return file.Chmod(0o600) }},
		{name: "writestring", call: func() error { _, err := file.WriteString("x"); return err }},
		{name: "writeto-same-share", call: func() error { _, err := file.WriteTo(destination); return err }},
		{name: "writeto-other-share", call: func() error { _, err := file.WriteTo(otherShareDestination); return err }},
	}
	for _, check := range checks {
		t.Run(check.name, func(t *testing.T) {
			if err := check.call(); !errors.Is(err, errReadOnly) {
				t.Fatalf("got %v, want %v", err, errReadOnly)
			}
		})
	}
}

func osFlagsName(flag int) string {
	return fmt.Sprintf("flags_%x", flag)
}
