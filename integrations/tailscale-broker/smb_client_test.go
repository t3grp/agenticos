package main

import (
	"bytes"
	"io"
	"testing"
)

func TestCheckedReaderChecksDeepPathOnceAtEOF(t *testing.T) {
	const depth = 12
	const chunkSize = 256 << 10
	directoryRoundTrips := 0
	reader := &checkedReader{
		read:  bytes.NewReader(bytes.Repeat([]byte("x"), 3<<20)).Read,
		close: func() error { return nil },
		checkFile: func() error { return nil },
		checkDirectories: func() error {
			directoryRoundTrips += depth
			return nil
		},
	}
	if _, err := io.CopyBuffer(io.Discard, reader, make([]byte, chunkSize)); err != nil {
		t.Fatal(err)
	}
	if want := depth; directoryRoundTrips != want {
		t.Fatalf("directory round trips = %d, want %d", directoryRoundTrips, want)
	}
}
