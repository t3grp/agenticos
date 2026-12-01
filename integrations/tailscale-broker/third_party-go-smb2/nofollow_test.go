package smb2

import (
	"context"
	"encoding/binary"
	"errors"
	"io"
	"os"
	"testing"

	. "github.com/hirochachacha/go-smb2/internal/erref"
	"github.com/hirochachacha/go-smb2/internal/msrpc"
	. "github.com/hirochachacha/go-smb2/internal/smb2"
)

func TestReadOnlyNoFollowRequest(t *testing.T) {
	for _, directory := range []bool{false, true} {
		req := readOnlyNoFollowRequest(directory)
		options := uint32(FILE_OPEN_REPARSE_POINT | FILE_SYNCHRONOUS_IO_NONALERT)
		if directory {
			options |= FILE_DIRECTORY_FILE
		}
		if req.CreateOptions != options || req.ShareAccess != FILE_SHARE_READ || req.CreateDisposition != FILE_OPEN || req.DesiredAccess != GENERIC_READ {
			t.Fatalf("unsafe create request: %+v", req)
		}
	}
}

func TestSetContextPreservesHandleOwnership(t *testing.T) {
	old, cancel := context.WithCancel(context.Background())
	originalShare := &Share{ctx: old}
	fd := &FileId{}
	file := &File{fs: originalShare, fd: fd, name: "directory", offset: 7, noMoreFiles: true}
	cancel()
	fresh := context.Background()
	file.m.Lock()
	file.SetContext(fresh)
	file.m.Unlock()
	if file.fs == originalShare || originalShare.ctx.Err() == nil || file.fs.ctx != fresh || file.fd != fd || file.offset != 7 || !file.noMoreFiles {
		t.Fatal("context replacement changed ownership or shared context")
	}
}

type probeCloser struct {
	closed bool
	err    error
}

func (p *probeCloser) Close() error { p.closed = true; return p.err }

func TestRootWriteDeniedUsesOnlyExistingRootRequests(t *testing.T) {
	want := []uint32{FILE_WRITE_DATA, FILE_APPEND_DATA, FILE_WRITE_EA, FILE_WRITE_ATTRIBUTES, FILE_DELETE_CHILD, DELETE, WRITE_DAC, WRITE_OWNER}
	readRootName := normPath(".")
	if readRootName != "" {
		t.Fatalf("SMB share root normalized to %q, want empty name", readRootName)
	}
	calls := 0
	denied, err := verifyRootWriteDenied(readRootName, func(req *CreateRequest) (io.Closer, error) {
		if calls >= len(want) || req.Name != readRootName || req.DesiredAccess != want[calls] || req.CreateDisposition != FILE_OPEN || req.CreateOptions != FILE_DIRECTORY_FILE|FILE_OPEN_REPARSE_POINT || req.ShareAccess != FILE_SHARE_READ|FILE_SHARE_WRITE|FILE_SHARE_DELETE {
			t.Fatalf("unsafe or incorrect probe: %+v", req)
		}
		calls++
		return nil, os.ErrPermission
	})
	if !denied || err != nil || calls != len(want) {
		t.Fatalf("denied=%v err=%v calls=%d", denied, err, calls)
	}
}

func TestRootWriteDeniedAcceptsExplicitReadOnlyStatuses(t *testing.T) {
	for _, denial := range []error{
		os.ErrPermission,
		&ResponseError{Code: uint32(STATUS_ACCESS_DENIED)},
		&ResponseError{Code: uint32(STATUS_CANNOT_DELETE)},
		&ResponseError{Code: uint32(STATUS_MEDIA_WRITE_PROTECTED)},
		&ResponseError{Code: uint32(STATUS_NETWORK_ACCESS_DENIED)},
	} {
		t.Run(denial.Error(), func(t *testing.T) {
			calls := 0
			denied, err := verifyRootWriteDenied(normPath("."), func(*CreateRequest) (io.Closer, error) {
				calls++
				return nil, denial
			})
			if !denied || err != nil || calls != 8 {
				t.Fatalf("denied=%v err=%v calls=%d", denied, err, calls)
			}
		})
	}
}

func TestRootWriteProbeFailsClosed(t *testing.T) {
	for _, test := range []struct {
		name     string
		probeErr error
		closeErr error
		wantErr  bool
	}{
		{"writable", nil, nil, false},
		{"close failed", nil, errors.New("close failed"), true},
		{"transport failed", errors.New("connection lost"), nil, true},
		{"sharing conflict", &ResponseError{Code: uint32(STATUS_SHARING_VIOLATION)}, nil, true},
		{"missing root", &ResponseError{Code: uint32(STATUS_OBJECT_NAME_NOT_FOUND)}, nil, true},
		{"unsupported", &ResponseError{Code: uint32(STATUS_NOT_SUPPORTED)}, nil, true},
	} {
		t.Run(test.name, func(t *testing.T) {
			closer := &probeCloser{err: test.closeErr}
			denied, err := verifyRootWriteDenied(normPath("."), func(*CreateRequest) (io.Closer, error) { return closer, test.probeErr })
			if denied || (err != nil) != test.wantErr || closer.closed != (test.probeErr == nil) {
				t.Fatalf("denied=%v err=%v closed=%v", denied, err, closer.closed)
			}
		})
	}
}

func TestShareEnumerationRejectsRPCFailureAndPagination(t *testing.T) {
	for _, code := range []uint32{5, 234} {
		output := make([]byte, 48)
		binary.LittleEndian.PutUint32(output[len(output)-4:], code)
		if names, err := completeShareEnumeration(output, msrpc.NetShareEnumAllResponseDecoder(output)); err == nil || names != nil {
			t.Fatalf("accepted RPC error %d", code)
		}
	}
}

func TestRootWriteProbeRejectsEachIndependentlyGrantedRight(t *testing.T) {
	for granted := 0; granted < 8; granted++ {
		calls := 0
		closer := &probeCloser{}
		denied, err := verifyRootWriteDenied(normPath("."), func(*CreateRequest) (io.Closer, error) {
			calls++
			if calls-1 == granted {
				return closer, nil
			}
			return nil, &ResponseError{Code: uint32(STATUS_ACCESS_DENIED)}
		})
		if denied || err != nil || !closer.closed || calls != granted+1 {
			t.Fatalf("granted=%d denied=%v err=%v calls=%d", granted, denied, err, calls)
		}
	}
}

// A name/comment ending in zero bytes is not an RPC success trailer.
func TestShareEnumerationRequiresCompletePacketAndTrailer(t *testing.T) {
	packet := make([]byte, 112)
	packet[0], packet[2], packet[3], packet[4] = 5, 2, 3, 0x10
	put := func(off int, n uint32) { binary.LittleEndian.PutUint32(packet[off:off+4], n) }
	binary.LittleEndian.PutUint16(packet[8:10], uint16(len(packet)))
	put(24, 1)
	put(28, 1)
	put(32, 1)
	put(36, 1)
	put(40, 1)
	put(44, 1)
	put(48, 1)
	put(56, 2)
	put(60, 5)
	put(68, 5)
	copy(packet[72:82], []byte{'t', 0, 'e', 0, 'a', 0, 'm', 0, 0, 0})
	put(84, 1)
	put(92, 1)
	put(100, 1)
	names, err := completeShareEnumeration(packet, msrpc.NetShareEnumAllResponseDecoder(packet))
	if err != nil || len(names) != 1 || names[0] != "team" {
		t.Fatalf("valid result: %v %v", names, err)
	}
	for n := 0; n < len(packet); n++ {
		truncated := append([]byte(nil), packet[:n]...)
		if n >= 10 {
			binary.LittleEndian.PutUint16(truncated[8:10], uint16(n))
		}
		if completeShareEnumerationPacket(truncated) {
			t.Fatalf("accepted truncation at %d", n)
		}
	}
	for _, off := range []int{3, 4, 8, 10, 24, 28, 32, 36, 40, 44, 48, 56, 64, 68, 80, 92, 96, 100, 104, 108} {
		changed := append([]byte(nil), packet...)
		if off == 56 {
			// A different nonzero referent ID is valid; a null comment pointer is not.
			changed[off] = 0
		} else {
			changed[off] ^= 1
		}
		if completeShareEnumerationPacket(changed) {
			t.Fatalf("accepted malformed field at %d", off)
		}
	}
}
