"""A clean SMB sync's size, timestamp and content fingerprints.

The manifest is stored inside SyncState.version, scoped by its configuration
fingerprint. A failed run never replaces it. Hash matches still go through the
existing ingestion path when an address changes, so moves replace the old
document and update its provenance rather than keeping a stale address.
"""

from pydantic import BaseModel, Field

from app.services.rag.connectors import RemoteFile


class SmbFileVersion(BaseModel):
    size: int | None
    modified: str | None
    digest: str


class SmbManifest(BaseModel):
    files: dict[str, SmbFileVersion] = Field(default_factory=dict, max_length=10_000)

    def unchanged(self, file: RemoteFile, *, stored_hash: str | None) -> bool:
        previous = self.files.get(file.source_path)
        return (
            previous is not None
            and file.size is not None
            and file.modified_at is not None
            and previous.size == file.size
            and previous.modified == (file.revision or file.modified_at.isoformat())
            and bool(stored_hash)
            and previous.digest == stored_hash
        )

    def record(self, file: RemoteFile, digest: str) -> None:
        self.files[file.source_path] = SmbFileVersion(
            size=file.size,
            modified=file.revision
            or (file.modified_at.isoformat() if file.modified_at is not None else None),
            digest=digest,
        )
