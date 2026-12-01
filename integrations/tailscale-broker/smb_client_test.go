package main

import (
	"bytes"
	"io"
	"testing"
)

func TestCheckedReaderRevalidatesDeepPathOnceAtEOF(t *testing.T) {
	const depth = 12
	const chunkSize = 256 << 10
	pathRoundTrips := 0
	reader := &checkedReader{
		read:      bytes.NewReader(bytes.Repeat([]byte("x"), 3<<20)).Read,
		close:     func() error { return nil },
		checkFile: func() error { return nil },
		checkLocation: func() error {
			pathRoundTrips += depth + 1 // Each parent plus the final file.
			return nil
		},
	}
	if _, err := io.CopyBuffer(io.Discard, reader, make([]byte, chunkSize)); err != nil {
		t.Fatal(err)
	}
	if want := depth + 1; pathRoundTrips != want {
		t.Fatalf("path round trips = %d, want %d", pathRoundTrips, want)
	}
}
