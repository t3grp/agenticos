# Local patch to go-smb2 v1.1.0

Source: github.com/hirochachacha/go-smb2, release v1.1.0.
The upstream BSD-2-Clause LICENSE and copyright attribution are unchanged.
The broker go.mod retains v1.1.0 and uses this directory through a local replace.

Changes in client.go:

- Public share and file mutation methods return `errReadOnly`; `OpenFile` rejects
  every write/create flag before issuing SMB requests. `srvsvc` opens `IPC$` with
  `O_RDWR` through a private helper only to perform share-enumeration RPCs; it
  does not write share files. Same-share server-side `WriteTo` copies are refused.
- OpenReadOnlyNoFollow uses FILE_OPEN, GENERIC_READ, FILE_SHARE_READ and
  FILE_OPEN_REPARSE_POINT, optionally FILE_DIRECTORY_FILE. It disables the
  library's symlink retry loop. No create, write or delete access is requested.
- SetContext replaces only the immutable Share context wrapper, on the original
  File. It does not copy the mutex, file ID ownership or finalizer. Callers must
  serialize it with all handle operations. The broker has one request owner.
- readOnlyNoFollowRequest exposes the request construction to package tests.
- VerifyRootReadOnly opens the existing root for reading first, then probes
  each independent mutation right on the empty SMB2 share-root filename (the
  library normalizes `.` to empty) with FILE_OPEN only. It sends no writes,
  creates, truncation, delete-on-close, or metadata changes. STATUS_ACCESS_DENIED
  and STATUS_CANNOT_DELETE (normalized by the connection layer), plus
  STATUS_NETWORK_ACCESS_DENIED and STATUS_MEDIA_WRITE_PROTECTED, count as
  explicit denials. Other errors fail closed. Successful opens are closed and
  reject admission. Probe share flags allow read/write/delete sharing to avoid
  mistaking a sharing conflict for access denial.
- ListSharenames validates a complete single RPC PDU and the full level-1 NDR
  trailer. Fragmented, truncated, authenticated or paginated responses fail closed,
  including ERROR_MORE_DATA and nonzero NetShareEnumAll results. It retains all enumerated names; no hidden/admin/IPC exception
  is filtered by the broker.

Upstream lint corrections: comments and the generated NTSTATUS description
correct upstream typos, and crypto/NDR local variable names are expanded
without changing values. The SPNEGO ASN.1 tags use the BER parser's recognized
`explicit` option.

SMB2 CREATE names remain share-relative. There is no parent-directory handle
field. FILE_OPEN_REPARSE_POINT and retained directory identity checks are best
effort only: servers may hide or follow symlinks despite the flag. Checks are
not atomic against privileged server-local writers. They provide no client-only
link confinement guarantee. The server must enforce the whole-share boundary,
read-only credentials throughout its tree, and prohibit links outside the share.
Root write denial does not prove descendant ACLs or hidden-share access denial.

Tests: nofollow_test.go checks request flags, independent mutation rights,
inconclusive errors, RPC errors and context ownership. The synthetic Samba fixture
uses `wide links = no` and exercises read-only access, server-enforced outside-link
refusal, cancellation, release and detectable namespace replacement. These tests
do not establish confinement on other server configurations.

Upstream follow-up: propose the no-follow open and exclusive-owner context API,
with protocol tests and the explicit share-relative limitation. Not submitted.

- SPNEGO CHOICE fields use implicit context tags on the single-item slices; explicit tags added an extra SEQUENCE and broke the existing wire-format vectors.
