"""SMB sync fingerprints, authority checks, and removal safety."""

import hashlib
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest

from app.core.secret_kinds import SmbAccountSecret
from app.db.vector_tables import VectorScope
from app.services.network_connections.smb import ShareUnavailableError
from app.services.rag.connectors import RemoteFile, RemoteListing
from app.services.rag.connectors.smb import SmbConfig, SmbConnector
from app.services.rag.ingestion import IngestionService
from app.services.rag.models import Document, DocumentMetadata, IngestionStatus
from app.services.rag.smb_sync import SmbManifest
from app.services.rag.vectorstore import BaseVectorStore
from app.services.sync_source import sync_fingerprint
from app.worker.tasks import rag_tasks

pytestmark = pytest.mark.anyio


STAMP = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)


def _file(path: str, *, size: int = 4, modified: datetime = STAMP) -> RemoteFile:
    return RemoteFile(
        id=path, name=Path(path).name, size=size, modified_at=modified, source_path=path
    )


def test_a_manifest_requires_size_time_and_stored_hash_to_skip():
    manifest = SmbManifest()
    remote = _file("smb://share/a.txt")
    manifest.record(remote, "digest")

    assert manifest.unchanged(remote, stored_hash="digest")
    assert not manifest.unchanged(remote, stored_hash=None)
    assert not manifest.unchanged(_file(remote.source_path, size=5), stored_hash="digest")
    assert not manifest.unchanged(
        _file(remote.source_path, modified=STAMP.replace(second=6)),
        stored_hash="digest",
    )


class _SmbFixture(SmbConnector):
    """A real SMB connector type with a deterministic in-memory share."""

    def __init__(
        self,
        files: list[RemoteFile],
        bodies: dict[str, bytes],
        *,
        complete: bool = True,
        authority_error: Exception | None = None,
    ):
        super().__init__()
        self.files = files
        self.bodies = bodies
        self.complete = complete
        self.authority_error = authority_error
        self.downloads: list[str] = []
        self.authority_checks = 0
        self.closed = False

    async def bind(self, organization_id, config, credential, *, authorize=None):
        assert isinstance(credential, SmbAccountSecret)
        self.authorize = authorize
        if authorize is not None:
            await authorize()
        self._config = SmbConfig.model_validate(config)

    async def check_authority(self):
        self.authority_checks += 1
        if self.authority_error is not None:
            raise self.authority_error

    async def list_files(self, config, credential):
        return RemoteListing(files=list(self.files), complete=self.complete)

    async def download_file(self, file, dest_dir, config=None, credential=None):
        self.downloads.append(file.source_path)
        destination = dest_dir / file.name
        destination.write_bytes(self.bodies[file.source_path])
        allowance = self._downloads().allowance(file.size)
        allowance.consume(destination.stat().st_size)
        self._downloads().record(destination, allowance)
        return destination

    async def aclose(self):
        self.closed = True


def _source(*, state=None):
    source_id = uuid4()
    return SimpleNamespace(
        id=source_id,
        organization_id=uuid4(),
        network_binding_user_id=uuid4(),
        connector_type="smb",
        config={"connection_id": uuid4(), "peer_id": "device", "share": "docs"},
        collection_name="docs",
        sync_mode="new_only",
        is_active=True,
        knowledge_base_id=uuid4(),
        secret_id=uuid4(),
        connected_account_id=None,
        organizational_unit=None,
        sync_state=state,
    )


async def _run_smb(
    monkeypatch,
    *,
    files,
    existing,
    bodies,
    state=None,
    complete=True,
    listing_complete=True,
    authority_error=None,
):
    source = _source(state=state)
    if state == "manifest":
        manifest = SmbManifest()
        for file in files:
            manifest.record(file, hashlib.sha256(bodies[file.source_path]).hexdigest())
        source.sync_state = {
            "version": manifest.model_dump_json(),
            "fingerprint": sync_fingerprint(
                source.config,
                collection_name=source.collection_name,
                sync_mode=source.sync_mode,
            ),
        }
    connector = _SmbFixture(
        files,
        bodies,
        complete=listing_complete,
        authority_error=authority_error,
    )
    source_service = MagicMock(
        get_source=AsyncMock(return_value=source),
        update_after_sync=AsyncMock(),
        open_sync_log=AsyncMock(return_value=SimpleNamespace(id=uuid4())),
    )
    log = SimpleNamespace(
        status="running",
        collection_name="docs",
        organization_id=source.organization_id,
        knowledge_base_id=source.knowledge_base_id,
    )
    ingester = MagicMock()
    ingester.scope = SimpleNamespace(
        collection_name="docs", knowledge_base_id=source.knowledge_base_id
    )
    ingester.document_ids_at = AsyncMock(return_value=[])
    ingester.remove_document = AsyncMock(return_value=True)
    ingester.existing_document = AsyncMock(
        side_effect=lambda _collection, path: existing.get(
            path, SimpleNamespace(document_id=None, content_hash=None)
        )
    )
    ingester.ingest_file = AsyncMock(
        return_value=SimpleNamespace(
            status=IngestionStatus.DONE,
            document_id="new-vector",
            replaced_document_id=None,
            chunk_count=1,
            error_message=None,
        )
    )
    db = MagicMock()
    db.execute = AsyncMock()
    db.refresh = AsyncMock()

    class _Ingestion:
        async def __aenter__(self):
            return ingester

        async def __aexit__(self, *_):
            return False

    @asynccontextmanager
    async def worker_db():
        yield db

    async def credential(*_args):
        return SmbAccountSecret(username="reader", password="password", domain=""), None

    removed_row = SimpleNamespace(
        id=uuid4(), vector_document_id="old-vector", source_path="smb://share/old.txt"
    )

    class Documents:
        def __init__(self, _db):
            pass

        stale_for_source = AsyncMock(return_value=[])
        unlisted_by_source = AsyncMock(return_value=[removed_row] if complete else [])
        release_claim = AsyncMock(return_value=removed_row)
        vector_scope = AsyncMock(return_value=SimpleNamespace())
        forget_document = AsyncMock()
        claim_listed = AsyncMock()

    monkeypatch.setattr(rag_tasks, "get_worker_db_context", worker_db)
    monkeypatch.setattr(rag_tasks, "SyncSourceService", lambda _db: source_service)
    monkeypatch.setattr(rag_tasks, "_connector_credential", credential)
    monkeypatch.setattr(rag_tasks, "authorize_smb_source", AsyncMock())
    monkeypatch.setattr(
        rag_tasks,
        "_source_knowledge_base",
        AsyncMock(
            return_value=SimpleNamespace(
                id=source.knowledge_base_id,
                collection_name="docs",
                ingestion_config={},
                embedding_model="test:model",
                vector_scope=VectorScope(
                    tenant=source.organization_id, knowledge_base_id=source.knowledge_base_id
                ),
            )
        ),
    )
    monkeypatch.setattr(rag_tasks, "_ingestion_service", lambda **_: _Ingestion())
    monkeypatch.setattr(rag_tasks, "_open_document_row", AsyncMock(return_value=str(uuid4())))
    monkeypatch.setattr(rag_tasks, "_settle_document_row", AsyncMock(return_value=True))
    monkeypatch.setattr("app.services.rag_document.RAGDocumentService", Documents)
    monkeypatch.setattr(
        rag_tasks,
        "IngestionConfigService",
        lambda _db: SimpleNamespace(
            resolved_image_model=AsyncMock(return_value=None),
            build_processor=AsyncMock(return_value=MagicMock()),
        ),
    )
    monkeypatch.setattr(rag_tasks, "assert_organization_within_budget", AsyncMock())
    monkeypatch.setattr(rag_tasks, "_record_embedding_spend", AsyncMock())
    audit = AsyncMock()
    monkeypatch.setattr(rag_tasks, "record_audit", audit)
    monkeypatch.setattr(
        rag_tasks,
        "knowledge_base_repo",
        MagicMock(get_by_id=AsyncMock(return_value=None)),
    )
    monkeypatch.setattr(
        "app.services.rag_sync.RAGSyncService",
        lambda _db: MagicMock(
            complete_sync=AsyncMock(
                return_value=SimpleNamespace(
                    id=uuid4(), triggered_by_user_id=None, started_at=datetime.now(UTC)
                )
            )
        ),
    )
    monkeypatch.setattr(
        rag_tasks,
        "sync_source_repo",
        MagicMock(lock=AsyncMock(), get_by_id=AsyncMock(return_value=source)),
    )
    monkeypatch.setattr(rag_tasks, "CONNECTOR_REGISTRY", {"smb": lambda: connector})
    monkeypatch.setattr(
        rag_tasks, "sync_log_repo", MagicMock(get_by_id=AsyncMock(return_value=log))
    )
    monkeypatch.setattr(
        rag_tasks,
        "NotificationService",
        lambda _db: MagicMock(sync_completed=AsyncMock(), sync_failed=AsyncMock()),
    )
    answer = await rag_tasks._sync_source(str(source.id), str(uuid4()))
    return answer, connector, source_service, Documents, audit


async def test_initial_smb_file_is_ingested_and_a_clean_run_records_counts(monkeypatch):
    remote = _file("smb://share/a.txt")
    answer, connector, _, _, audit = await _run_smb(
        monkeypatch, files=[remote], existing={}, bodies={remote.source_path: b"data"}
    )
    assert answer["ingested"] == 1
    assert answer["failed"] == 0
    assert connector.downloads == [remote.source_path]
    assert connector.closed
    details = audit.await_args.kwargs["details"]
    assert details["files"] == 1
    assert details["bytes"] == 4
    assert details["duration_seconds"] >= 0


async def test_a_manifest_match_skips_transfer(monkeypatch):
    remote = _file("smb://share/a.txt")
    existing = {
        remote.source_path: SimpleNamespace(
            document_id="old", content_hash=hashlib.sha256(b"data").hexdigest()
        )
    }
    answer, connector, _, _, _ = await _run_smb(
        monkeypatch,
        files=[remote],
        existing=existing,
        bodies={remote.source_path: b"data"},
        state="manifest",
    )
    assert answer["skipped"] == 1
    assert answer["ingested"] == 0
    assert connector.downloads == []


async def test_a_changed_smb_file_is_reingested(monkeypatch):
    remote = _file("smb://share/a.txt", size=5)
    existing = {remote.source_path: SimpleNamespace(document_id="old", content_hash="old-digest")}
    answer, connector, _, _, _ = await _run_smb(
        monkeypatch,
        files=[remote],
        existing=existing,
        bodies={remote.source_path: b"new!!"},
    )
    assert answer["ingested"] == 1
    assert connector.downloads == [remote.source_path]


async def test_a_failed_or_incomplete_listing_does_not_remove_unlisted_documents(
    monkeypatch,
):
    remote = _file("smb://share/a.txt")
    answer, _connector, _, documents, _ = await _run_smb(
        monkeypatch,
        files=[remote],
        existing={},
        bodies={remote.source_path: b"data"},
        complete=False,
        listing_complete=False,
    )
    assert answer["removed"] == 0
    documents.unlisted_by_source.assert_not_awaited()


@pytest.mark.security
async def test_revoked_smb_authority_stops_before_removal(monkeypatch):
    remote = _file("smb://share/a.txt")
    answer, _connector, _, documents, _ = await _run_smb(
        monkeypatch,
        files=[remote],
        existing={},
        bodies={remote.source_path: b"data"},
        authority_error=ShareUnavailableError(message="revoked"),
    )
    assert answer["status"] == "error"
    documents.unlisted_by_source.assert_not_awaited()


async def test_a_complete_empty_share_removes_the_old_document(monkeypatch):
    answer, _, _, documents, _ = await _run_smb(monkeypatch, files=[], existing={}, bodies={})
    assert answer["removed"] == 1
    assert answer["failed"] == 0
    documents.forget_document.assert_awaited_once()


@pytest.mark.parametrize("same_content", [True, False])
async def test_moves_match_hashes_and_equal_basenames_do_not_replace_other_content(
    tmp_path, same_content
):
    old_path, new_path = "smb://share/old/a.txt", "smb://share/new/a.txt"
    digest = hashlib.sha256(b"data").hexdigest()
    store = MagicMock()
    store.get_documents = AsyncMock(
        return_value=[
            SimpleNamespace(
                document_id="old-vector",
                filename="a.txt",
                additional_info={"source_path": old_path, "content_hash": digest},
            )
        ]
    )
    store.find_existing_document = BaseVectorStore.find_existing_document.__get__(store)
    store.insert_document = AsyncMock()
    store.delete_document = AsyncMock()
    document = Document(
        pages=[],
        metadata=DocumentMetadata(
            filename="a.txt",
            filesize=4,
            filetype="txt",
            content_hash=digest if same_content else hashlib.sha256(b"else").hexdigest(),
        ),
    )
    processor = MagicMock(process_file=AsyncMock(return_value=document))
    scope = VectorScope(tenant=uuid4(), knowledge_base_id=uuid4())
    ingester = IngestionService(processor, store, scope=scope)
    assert (await ingester.existing_document("docs", new_path)).document_id is None
    path = tmp_path / "a.txt"
    path.write_bytes(b"data")
    result = await ingester.ingest_file(path, "docs", source_path=new_path, source="smb")
    assert result.status is IngestionStatus.DONE
    assert document.metadata.source_path == new_path
    store.insert_document.assert_awaited_once()
    if same_content:
        assert result.replaced_document_id == "old-vector"
        store.delete_document.assert_awaited_once_with("docs", "old-vector", scope)
    else:
        assert result.replaced_document_id is None
        store.delete_document.assert_not_awaited()


def test_the_manifest_preserves_sub_microsecond_modification_times():
    file = _file("smb://share/a.txt").model_copy(update={"revision": "1700000000000000001"})
    manifest = SmbManifest()
    manifest.record(file, "digest")
    assert manifest.unchanged(file, stored_hash="digest")
    changed = file.model_copy(update={"revision": "1700000000000000002"})
    assert not manifest.unchanged(changed, stored_hash="digest")
